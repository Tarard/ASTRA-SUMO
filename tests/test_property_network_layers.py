"""Properties of the layer cut, drawn from the bugs fixed in ``core/network/network_layers.py``."""
from __future__ import annotations

import copy
import math
from pathlib import Path
import tempfile
from unittest import mock
import xml.etree.ElementTree as ET

from hypothesis import given, settings, strategies as st

from astra_sumo.core.candidate_contracts import file_sha256
from astra_sumo.core.network import network_layers
from astra_sumo.core.network.network_layers import (
    NETWORK_LAYER_CLASSES,
    _changes_outside_programs,
    _cut_program,
    _declaration,
    _layer_identity,
    _layer_keyed_master_links,
    _layer_selection,
    _outermost_roundabouts,
    _restore_signal_programs,
    _rewritten_programs,
    _same_frame,
    _same_sequence,
    _shape_shift,
    _signal_restore_outcome,
    _signal_restore_plan,
    _write_signal_restore,
    measure_tls_cycles,
)
from astra_sumo.core.network.network_plan import NETWORK_LAYER_OPTIONS, derive_network_plan, resolve_network_layers

_CLASSES = ("passenger", "bus", "truck", "bicycle", "pedestrian", "delivery", "tram", "emergency")
_EXPLORE_WORDS = {"measured", "no_effect", "blocked"}


def _split(draw, seconds: int) -> list[int]:
    """Whole seconds split into one to three positive parts."""
    parts = []
    while seconds > 1 and len(parts) < 2 and draw(st.booleans()):
        part = draw(st.integers(1, seconds - 1))
        parts.append(part)
        seconds -= part
    return [*parts, seconds]


def _per_second(phases, index: int) -> list[str]:
    """Slow reference: the signal of one link in every second of the cycle."""
    return [state[index] for seconds, state in phases for _ in range(int(seconds))]


@st.composite
def inventories(draw):
    """A master inventory as ``_net_inventory`` returns it: roads, connections and signalled connections."""
    edges = {}
    for index in range(draw(st.integers(1, 6))):
        lanes = draw(st.integers(1, 3))
        edges[f"e{index}"] = {
            "lanes": [f"e{index}_{lane}" for lane in range(lanes)],
            "permissions": [frozenset(draw(st.sets(st.sampled_from(_CLASSES), max_size=3))) for _ in range(lanes)],
            "orig_ids": [draw(st.sampled_from([None, "11", "12"])) for _ in range(lanes)],
            "ends": (f"n{draw(st.integers(0, 3))}", f"n{draw(st.integers(0, 3))}"),
            "geometry": [(10.0, "0.00,0.00 10.00,0.00")] * lanes,
        }
    ids = sorted(edges)
    pairs = draw(st.lists(st.tuples(st.sampled_from(ids), st.sampled_from(ids)), max_size=8, unique=True))
    widths = {f"t{index}": 0 for index in range(draw(st.integers(0, 2)))}
    connections, right_of_way, links = {}, {}, {}
    for first, last in pairs:
        key = (first, "0", last, "0")
        tl = draw(st.sampled_from(["", *widths]))
        index = ""
        if tl:
            index = str(widths[tl])
            widths[tl] += 1
            links[("connection", *key)] = ((tl, index),)
        connections[key] = (tl, index)
        right_of_way[key] = ("s", "M")
    programs = {}
    for tl, width in widths.items():
        if width:
            phases = draw(st.lists(st.tuples(st.integers(1, 30).map(float), st.text("Gyr", min_size=width, max_size=width)),
                                   min_size=1, max_size=4))
            programs[(tl, "0")] = {"type": "static", "offset": "0", "phases": phases}
    junctions = {node for edge in edges.values() for node in edge["ends"]}
    return {"location": {"netOffset": "10.00,-5.50", "projParameter": "!"}, "edges": edges, "junctions": junctions,
            "junction_details": {node: ("priority", "0.00,0.00 1.00,1.00") for node in junctions},
            "programs": programs, "connections": connections, "right_of_way": right_of_way, "controlled_links": links}


def _cut(draw, master, kept):
    """What a cut that only removes roads leaves: the kept roads with everything between them as in the master."""
    edges = {edge_id: copy.deepcopy(master["edges"][edge_id]) for edge_id in kept}
    links = {key: value for key, value in master["controlled_links"].items() if key[1] in kept and key[3] in kept}
    controllers = {tl for values in links.values() for tl, _ in values}
    programs = {}
    for (tl, program_id), program in master["programs"].items():
        if tl in controllers:
            # netconvert may split or merge phases: the phase list is layer-specific, the timeline is not.
            phases = [(float(part), state) for seconds, state in program["phases"] for part in _split(draw, int(seconds))]
            programs[(tl, program_id)] = {**program, "phases": phases}
    junctions = {node for edge in edges.values() for node in edge["ends"]}
    return {"location": dict(master["location"]), "edges": edges, "junctions": junctions,
            "junction_details": {node: master["junction_details"][node] for node in junctions}, "programs": programs,
            "connections": {key: value for key, value in master["connections"].items() if key[0] in kept and key[2] in kept},
            "right_of_way": {key: value for key, value in master["right_of_way"].items()
                             if key[0] in kept and key[2] in kept},
            "controlled_links": links}


@given(inventories(), st.sampled_from(sorted(NETWORK_LAYER_CLASSES)))
def test_a_layer_selection_partitions_the_master_roads_by_what_their_lanes_allow(master, layer):
    """38650f7b: every master road is kept or removed exactly once; it is kept exactly when one of its lanes allows
    a class of the layer, and the removed roads are counted once by their permission signature."""
    selection = _layer_selection(master, layer)
    kept, removed = selection["kept_edge_ids"], selection["removed_edge_ids"]
    assert sorted([*kept, *removed]) == sorted(master["edges"]) and not set(kept) & set(removed)
    classes = NETWORK_LAYER_CLASSES[layer]
    for edge_id, edge in master["edges"].items():
        serves = classes is None or any(set(lane) & set(classes) for lane in edge["permissions"])
        assert (edge_id in kept) == serves
    assert sum(selection["removed_by_permission_signature"].values()) == len(removed)
    assert set(kept) <= set(_layer_selection(master, "multimodal")["kept_edge_ids"])


@given(inventories(), st.data())
def test_a_cut_that_only_removes_roads_passes_every_identity_check_however_its_phases_are_split(master, data):
    """38650f7b, d616d643: the vehicle roads of a master with everything between them unchanged are a layer whose
    identity is ``measured`` with every check true, also when a phase is written as several phases of one state."""
    kept = set(_layer_selection(master, "vehicle")["kept_edge_ids"])
    layer = _cut(data.draw, master, kept)
    identity = _layer_identity(master, layer, kept)
    assert identity["status"] == "measured" and all(identity["checks"].values()), identity.get("failed_checks")
    assert "review_reason" not in identity and identity["changed_timeline_controllers"] == []
    assert identity["retained_edge_count"] == len(kept)
    assert identity["removed_tls_ids"] == sorted({tl for tl, _ in master["programs"]} - {tl for tl, _ in layer["programs"]})
    assert identity["geometry"]["changed_lane_count"] == 0 and identity["right_of_way"]["changed_connection_count"] == 0


@given(inventories(), st.data())
def test_a_layer_that_changes_what_it_kept_is_blocked_by_the_check_for_that_change(master, data):
    """38650f7b: a layer whose retained lane allows other classes, names another origin, lost a connection between
    kept roads, moved its frame, lacks a selected road or holds a road the master does not have is ``blocked`` and
    the failed checks name the change."""
    kept = set(master["edges"])
    layer = _cut(data.draw, master, kept)
    changes = ["permission", "orig_id", "frame", "missing_road", "foreign_road"]
    if layer["connections"]:
        changes.append("connection")
    change = data.draw(st.sampled_from(changes))
    edge_id = data.draw(st.sampled_from(sorted(kept)))
    if change == "permission":
        lane = layer["edges"][edge_id]["permissions"]
        lane[0] = lane[0] ^ {data.draw(st.sampled_from(_CLASSES))}
        expected = "lane_permissions_equal"
    elif change == "orig_id":
        layer["edges"][edge_id]["orig_ids"][0] = "other"
        expected = "orig_ids_equal"
    elif change == "frame":
        layer["location"]["netOffset"] = f"{10.0 + data.draw(st.sampled_from([0.01, -0.5, 3.0])):.2f},-5.50"
        expected = "location_equal"
    elif change == "missing_road":
        del layer["edges"][edge_id]
        expected = "selected_edges_realized"
    elif change == "foreign_road":
        layer["edges"]["foreign"] = copy.deepcopy(layer["edges"][edge_id])
        expected = "edge_ids_subset_of_master"
    else:
        del layer["connections"][data.draw(st.sampled_from(sorted(layer["connections"])))]
        expected = "connections_between_retained_edges_kept"
    identity = _layer_identity(master, layer, kept)
    assert (identity["status"], identity["reason"]) == ("blocked", "layer_identity_check_failed")
    assert expected in identity["failed_checks"]
    assert identity["failed_checks"] == sorted(key for key, ok in identity["checks"].items() if not ok)


@st.composite
def crossing_layers(draw):
    """A controller that signals only crossings, each over one or two roads, and a layer that keeps some roads."""
    crossed = {index: [f"x{index}a", f"x{index}b"][:draw(st.integers(1, 2))] for index in range(draw(st.integers(1, 4)))}
    durations = draw(st.lists(st.integers(1, 5), min_size=1, max_size=4))
    width = len(crossed)

    def states():
        return [draw(st.text("Gr", min_size=width, max_size=width)) for _ in durations]

    master_states = states()
    layer_states = states() if draw(st.booleans()) else master_states
    roads = sorted(road for group in crossed.values() for road in group)
    kept = set(draw(st.lists(st.sampled_from(roads), unique=True)))

    def inventory(phases, links, edges):
        return {"edges": {edge: {"lanes": [], "permissions": [], "orig_ids": []} for edge in edges},
                "junctions": {"J"}, "location": {}, "connections": {},
                "programs": {("t", "0"): {"type": "static", "offset": "0", "phases": phases}},
                "controlled_links": {("crossing", "J", " ".join(group)): (("t", str(index)),)
                                     for index, group in links.items()}}

    master_phases = [(float(seconds), state) for seconds, state in zip(durations, master_states)]
    layer_phases = [(float(part), state) for seconds, state in zip(durations, layer_states)
                    for part in _split(draw, seconds)]
    remaining = {index: [road for road in group if road in kept] for index, group in crossed.items()}
    remaining = {index: group for index, group in remaining.items() if group}
    return (inventory(master_phases, crossed, roads), inventory(layer_phases, remaining, sorted(kept)), kept, crossed,
            remaining)


@given(crossing_layers())
def test_changed_crossing_timelines_need_review_only_where_the_controller_lost_a_crossing(case):
    """d616d643, 70eab035: a crossing that keeps some of its crossed roads is the same signal link. With every link
    showing the master's signal in every second the layer is ``measured``; a changed crossing timeline is a review
    reason when the controller lost a crossing and blocks the layer when it lost none."""
    master, layer, kept, crossed, remaining = case
    identity = _layer_identity(master, layer, kept)
    master_phases, layer_phases = master["programs"][("t", "0")]["phases"], layer["programs"][("t", "0")]["phases"]
    differing = [index for index in remaining
                 if _per_second(master_phases, index) != _per_second(layer_phases, index)]
    assert identity["reduced_crossing_count"] == sum(len(group) < len(crossed[index]) for index, group in remaining.items())
    assert identity["removed_controlled_link_count"] == len(crossed) - len(remaining)
    assert identity["status"] in _EXPLORE_WORDS
    if not differing:
        assert identity["status"] == "measured" and "review_reason" not in identity
        assert identity["changed_timeline_controllers"] == []
    elif len(remaining) < len(crossed):
        assert (identity["status"], identity["review_reason"]) == ("measured", "crossing_signal_timelines_replanned")
        assert identity["replanned_crossing_link_count"] == len(differing)
        assert identity["changed_signal_timeline_count"] == 0
    else:
        assert (identity["status"], identity["failed_checks"]) == ("blocked", ["controlled_link_timelines_equal"])
        assert identity["changed_signal_timeline_count"] == len(differing) and "review_reason" not in identity


@given(st.data())
def test_master_links_under_layer_keys_keep_every_signal_index_and_rename_only_reduced_crossings(data):
    """70eab035: keyed for a layer, every master signal index stays under exactly one key; only a crossing that
    keeps some but not all of its crossed roads gets a new key, the roads it keeps, and is listed as reduced."""
    roads = ["a", "b", "c", "d"]
    links, index = {}, 0
    groups = data.draw(st.lists(st.tuples(st.sampled_from(["J", "K"]), st.frozensets(st.sampled_from(roads), min_size=1)),
                                max_size=5, unique=True))
    for junction, group in groups:
        links[("crossing", junction, " ".join(sorted(group)))] = (("t", str(index)),)
        index += 1
    for first, last in data.draw(st.lists(st.tuples(st.sampled_from(roads), st.sampled_from(roads)), max_size=4, unique=True)):
        links[("connection", first, "0", last, "0")] = (("t", str(index)),)
        index += 1
    layer_roads = dict.fromkeys(data.draw(st.sets(st.sampled_from(roads))))

    keyed, reduced = _layer_keyed_master_links(links, layer_roads)

    assert sorted(value for values in keyed.values() for value in values) == sorted(
        value for values in links.values() for value in values)
    expected_reduced = []
    for key, values in links.items():
        new_key = key
        if key[0] == "crossing":
            remaining = [road for road in key[2].split() if road in layer_roads]
            if remaining and len(remaining) < len(key[2].split()):
                new_key = ("crossing", key[1], " ".join(remaining))
                expected_reduced.append({"junction": key[1], "master_crossing_edges": key[2],
                                         "layer_crossing_edges": " ".join(remaining)})
        assert set(values) <= set(keyed[new_key])
    assert reduced == expected_reduced
    assert all(values == tuple(sorted(values)) for values in keyed.values())


@given(st.lists(st.integers(-10**7, 10**7), min_size=1, max_size=3), st.integers(2, 9), st.integers(2, 9),
       st.sampled_from([0, 0, 1, -1, 250]), st.booleans())
def test_the_frame_is_the_same_at_any_written_precision_and_differs_from_a_centimetre_on(cents, first, second, shift,
                                                                                         projection):
    """70eab035: two location elements name one frame exactly when the projection text is equal and the offsets are
    equal as numbers, whatever number of decimals each file was written with."""
    values = [cent / 100 for cent in cents]
    master = {"netOffset": ",".join(f"{value:.{first}f}" for value in values), "projParameter": "+proj=utm +zone=33"}
    moved = [values[0] + shift / 100, *values[1:]]
    layer = {"netOffset": ",".join(f"{value:.{second}f}" for value in moved),
             "projParameter": "+proj=utm +zone=33" if projection else "!"}
    assert _same_frame(master, layer) == (shift == 0 and projection)
    assert _same_frame(layer, master) == _same_frame(master, layer)


@given(st.lists(st.tuples(st.integers(-10**5, 10**5), st.integers(-10**5, 10**5)), min_size=1, max_size=5),
       st.integers(-500, 500), st.integers(-500, 500), st.integers(0, 2))
def test_a_shape_shift_is_the_largest_point_displacement_and_unknown_when_points_were_added(points, dx, dy, extra):
    """70eab035: recomputed geometry is measured: a shape moved as a whole shifts by the length of the move, an
    unchanged shape by zero, and a shape with another point count has no shift."""
    before = " ".join(f"{x / 100:.2f},{y / 100:.2f}" for x, y in points)
    after = " ".join(f"{(x + dx) / 100:.2f},{(y + dy) / 100:.2f}" for x, y in points)
    assert _shape_shift(before, before) == 0.0
    assert math.isclose(_shape_shift(before, after), math.hypot(dx, dy) / 100, abs_tol=1e-6)
    assert _shape_shift(after, before) == _shape_shift(before, after)
    if extra:
        assert _shape_shift(before, after + " 0.00,0.00" * extra) is None


@st.composite
def programs(draw, *, min_width: int = 1):
    """A signal program as runs of one state: (state, seconds) with neighbouring states different."""
    width = draw(st.integers(min_width, 3))
    runs: list[tuple[str, int]] = []
    for state in draw(st.lists(st.text("Gyr", min_size=width, max_size=width), min_size=1, max_size=4)):
        if not runs or runs[-1][0] != state:
            runs.append((state, draw(st.integers(1, 40))))
    return runs


def _logic(draw, runs, *, bounds: bool = True, kind: str = "static") -> ET.Element:
    """A tlLogic that runs ``runs``, each run written as one to three phases, some with minDur and maxDur."""
    logic = ET.Element("tlLogic", id="c", type=kind, programID="0", offset="0")
    for state, seconds in runs:
        for part in _split(draw, seconds):
            phase = ET.SubElement(logic, "phase", duration=str(part), state=state)
            if bounds and draw(st.booleans()):
                phase.set("minDur", "5")
                phase.set("maxDur", "50")
    ET.SubElement(logic, "param", key="k", value="v")
    return logic


def _seconds(runs) -> list[str]:
    return [state for state, seconds in runs for _ in range(seconds)]


@given(programs(), programs(), st.sampled_from(["static", "actuated"]), st.data())
def test_two_programs_run_the_same_sequence_exactly_when_every_second_shows_the_same_state(first, second, kind, data):
    """0eb9a7e6, log 2026-12-12 actuated phases in the layer cut: however runs of one state are split into phases,
    with or without minDur and maxDur, two declarations count as the same sequence exactly when they show the same
    state in every second; a phase that names its successor never does."""
    other = first if data.draw(st.booleans()) else second
    expected, found = _logic(data.draw, first, kind=kind), _logic(data.draw, other, kind=kind)
    same = _seconds(first) == _seconds(other)
    assert _same_sequence(found, expected) == same
    assert _same_sequence(expected, found) == same
    phase = data.draw(st.sampled_from(found.findall("phase")))
    phase.set("next", "0")
    assert not _same_sequence(found, expected) and not _same_sequence(expected, found)


@given(programs(min_width=2), st.data())
def test_a_restored_program_is_held_when_it_runs_the_cut_master_sequence_and_rewritten_otherwise(runs, data):
    """0eb9a7e6, 20694fc7, log 2026-12-12 actuated phases in the layer cut: a restored program counts as held when
    it runs the master's states cut to the layer's links for the same seconds, merged or not, fixed-time or with
    minDur and maxDur; with another second, another state or no program at all it is reported as rewritten."""
    master = _logic(data.draw, runs, kind=data.draw(st.sampled_from(["static", "actuated"])))
    width = data.draw(st.integers(1, len(runs[0][0]) - 1))
    planned = [{"tl": "c", "program_id": "0", "state_length": width}]
    sources = {("c", "0"): ET.tostring(master, encoding="unicode")}
    cut_runs: list[tuple[str, int]] = []
    for state, seconds in runs:
        if cut_runs and cut_runs[-1][0] == state[:width]:
            cut_runs[-1] = (state[:width], cut_runs[-1][1] + seconds)
        else:
            cut_runs.append((state[:width], seconds))

    def restored(logic):
        return {"programs": {("c", "0"): {"source": ET.tostring(logic, encoding="unicode")}}}

    kind = master.get("type")
    assert _rewritten_programs(sources, restored(_logic(data.draw, cut_runs, kind=kind)), planned) == []
    assert _rewritten_programs(sources, restored(_cut_program(sources[("c", "0")], width)), planned) == []
    position = data.draw(st.integers(0, len(cut_runs) - 1))
    longer = [(state, seconds + (index == position)) for index, (state, seconds) in enumerate(cut_runs)]
    assert _rewritten_programs(sources, restored(_logic(data.draw, longer, kind=kind)), planned) == [["c", "0"]]
    flipped = [(state if index != position else ("G" if state[0] != "G" else "r") + state[1:], seconds)
               for index, (state, seconds) in enumerate(cut_runs)]
    assert _rewritten_programs(sources, restored(_logic(data.draw, flipped, kind=kind)), planned) == [["c", "0"]]
    assert _rewritten_programs(sources, {"programs": {}}, planned) == [["c", "0"]]


@given(programs(), st.integers(0, 4), st.data())
def test_a_cut_program_keeps_everything_but_the_cut_state_columns(runs, width, data):
    """20694fc7: the program loaded back into a layer is the master declaration with every state cut to the layer's
    length: durations, bounds, attributes and parameters stay, and cutting again changes nothing."""
    master = _logic(data.draw, runs, kind="actuated")
    source = ET.tostring(master, encoding="unicode")
    cut = _cut_program(source, width)
    assert cut.attrib == master.attrib
    assert [phase.get("state") for phase in cut.findall("phase")] == [phase.get("state")[:width]
                                                                     for phase in master.findall("phase")]
    for found, declared in zip(cut.findall("phase"), master.findall("phase"), strict=True):
        assert {**found.attrib, "state": ""} == {**declared.attrib, "state": ""}
    assert [_declaration(child) for child in cut if child.tag != "phase"] == [
        _declaration(child) for child in master if child.tag != "phase"]
    assert _declaration(_cut_program(ET.tostring(cut, encoding="unicode"), width)) == _declaration(cut)
    if width >= len(runs[0][0]):
        assert _declaration(cut) == _declaration(master)


@st.composite
def restore_cases(draw):
    """A controller of crossings, the crossings a layer keeps and the states netconvert planned for the layer."""
    count = draw(st.integers(1, 4))
    kept = sorted(draw(st.sets(st.integers(0, count - 1))))
    moved = len(kept) >= 2 and draw(st.booleans())
    length = draw(st.integers(1, count + 1))
    uniform = draw(st.booleans())
    phase_count = draw(st.integers(1, 3))

    def inventory(width, links, widths=None):
        phases = [(10.0, "G" * (widths[index] if widths else width)) for index in range(phase_count)]
        return {"edges": {f"x{index}": {"lanes": [], "permissions": [], "orig_ids": []} for index in links},
                "junctions": {"J"}, "location": {}, "connections": {},
                "programs": {("t", "0"): {"type": "static", "offset": "0", "phases": phases,
                                          "source": '<tlLogic id="t" type="static" programID="0" offset="0">'
                                                    + "".join(f'<phase duration="{d}" state="{s}"/>' for d, s in phases)
                                                    + "</tlLogic>"}},
                "controlled_links": {("crossing", "J", f"x{index}"): (("t", str(position)),)
                                     for index, position in links.items()}}

    master = inventory(count, {index: index for index in range(count)})
    positions = {index: index for index in kept}
    if moved:
        positions[kept[0]], positions[kept[1]] = positions[kept[1]], positions[kept[0]]
    widths = None if uniform or phase_count == 1 else [length + (index == 0) for index in range(phase_count)]
    layer = inventory(length, positions, widths)
    return master, layer, count, kept, moved, length, widths is None


@given(restore_cases())
def test_a_program_is_planned_for_restore_only_when_every_cut_column_belongs_to_no_retained_link(case):
    """20694fc7: each changed controller is planned or skipped exactly once. It is planned only when it lost a
    crossing, its states got shorter and every retained link keeps its index below the cut; the cut columns are then
    those from the layer's length on and no retained link uses one."""
    master, layer, count, kept, moved, length, uniform = case
    plan = _signal_restore_plan(master, layer, [["t", "0"], ["unknown", "0"]])
    rows = [*plan["planned"], *plan["skipped"]]
    assert sorted((row["tl"], row["program_id"]) for row in rows) == [("t", "0"), ("unknown", "0")]
    assert {"tl": "unknown", "program_id": "0", "reason": "program_without_phases"} in plan["skipped"]
    if len(kept) == count:
        expected = "controller_lost_no_crossing"
    elif not uniform:
        expected = "state_length_not_uniform"
    elif length >= count:
        expected = "layer_states_not_shorter_than_master"
    elif moved or any(index >= length for index in kept):
        expected = "retained_link_index_changed_or_cut"
    else:
        expected = None
    if expected:
        assert plan["planned"] == [] and {"tl": "t", "program_id": "0", "reason": expected} in plan["skipped"]
        return
    (row,) = plan["planned"]
    assert row["cut_link_indices"] == list(range(length, count)) and row["cut_link_kinds"] == ["crossing"]
    assert (row["state_length"], row["master_state_length"]) == (length, count)
    used = {int(index) for values in layer["controlled_links"].values() for _, index in values}
    assert not used & set(row["cut_link_indices"])
    with tempfile.TemporaryDirectory() as folder:
        written = _write_signal_restore(master, plan["planned"], Path(folder) / "restore.tll.xml")
        logics = ET.parse(written["path"]).getroot().findall("tlLogic")
        assert written["controller_count"] == len(logics) == 1 and written["sha256"] == file_sha256(Path(written["path"]))
        assert [phase.get("state") for phase in logics[0].findall("phase")] == [
            state[:length] for _, state in master["programs"][("t", "0")]["phases"]]


_CHECK_NAMES = ("lane_ids_equal", "location_equal", "controlled_link_timelines_equal")
_CONTROLLERS = (("t", "0"), ("u", "0"), ("v", "1"))


@given(st.fixed_dictionaries({name: st.booleans() for name in _CHECK_NAMES}),
       st.fixed_dictionaries({name: st.booleans() for name in _CHECK_NAMES}),
       st.sets(st.sampled_from(_CONTROLLERS)), st.sets(st.sampled_from(_CONTROLLERS)))
def test_a_restore_replaces_the_first_cut_only_with_fewer_changed_controllers_and_no_lost_check(first_checks, checks,
                                                                                               before, after):
    """20694fc7: the restored conversion replaces the first cut exactly when no identity check that held fails and
    the controllers with a changed timeline are a proper subset of the first cut's; the status is ``measured``
    exactly then and ``blocked`` with a reason otherwise."""
    first = {"checks": first_checks, "changed_timeline_controllers": sorted(list(row) for row in before)}
    restored = {"checks": checks, "changed_timeline_controllers": sorted(list(row) for row in after)}
    outcome = _signal_restore_outcome(first, restored)
    regressed = sorted(name for name in _CHECK_NAMES if first_checks[name] and not checks[name])
    replaced = not regressed and after < before
    assert outcome["restored"]["replaced_first_cut"] is replaced
    assert outcome["restored"]["regressed_checks"] == regressed
    assert outcome["status"] == ("measured" if replaced else "blocked")
    assert ("reason" in outcome) == (not replaced or bool(after))
    if not replaced:
        assert outcome["reason"] == ("signal_restore_changed_other_identity" if regressed
                                     else "signal_timelines_not_restored")


_ENTRY = st.tuples(st.frozensets(st.sampled_from(["1", "2", "3", "4"]), min_size=1),
                   st.frozensets(st.sampled_from(["a", "b", "c", "d"]), min_size=1))


@given(st.sets(_ENTRY, max_size=6), st.data())
def test_outermost_roundabouts_cover_every_entry_and_ignore_entries_inside_another(entries, data):
    """0eb9a7e6: the outermost roundabout entries are entries none of which lies inside another, every entry lies
    inside one of them, and adding or dropping an entry that lies inside another entry does not change them."""
    outer = _outermost_roundabouts(entries)
    assert outer <= entries
    assert all(any(entry[0] <= top[0] and entry[1] <= top[1] for top in outer) for entry in entries)
    assert not any(one != other and one[0] <= other[0] and one[1] <= other[1] for one in outer for other in outer)
    if outer:
        top = data.draw(st.sampled_from(sorted(outer, key=lambda entry: (sorted(entry[0]), sorted(entry[1])))))
        inside = (frozenset(data.draw(st.sets(st.sampled_from(sorted(top[0])), min_size=1))),
                  frozenset(data.draw(st.sets(st.sampled_from(sorted(top[1])), min_size=1))))
        assert _outermost_roundabouts(entries | {inside}) == outer
    contained = entries - outer
    assert _outermost_roundabouts(entries - set(data.draw(st.lists(st.sampled_from(sorted(
        contained, key=lambda entry: (sorted(entry[0]), sorted(entry[1])))), max_size=3)) if contained else [])) == outer


def _net_text(comment, lines, program, roundabouts, *, root='<net version="1.20">'):
    return ('<?xml version="1.0" encoding="UTF-8"?>\n' + f"<!-- {comment} -->\n" + root + "\n"
            + "".join(f"    {line}\n" for line in lines)
            + '    <tlLogic id="t&amp;1" type="static" programID="0" offset="0">\n'
            + "".join(f'        <phase duration="{seconds}" state="{state}"/>\n' for state, seconds in program)
            + "    </tlLogic>\n"
            + "".join(f'    <roundabout nodes="{" ".join(sorted(nodes))}" edges="{" ".join(sorted(edges))}"/>\n'
                      for nodes, edges in roundabouts)
            + "</net>\n")


@settings(max_examples=40)
@given(programs(), programs(), st.data())
def test_two_conversions_are_equal_outside_the_restored_programs_up_to_contained_roundabout_entries(first_program,
                                                                                                    second_program, data):
    """0eb9a7e6, 20694fc7: two conversions that differ in the header, the restored program and the roundabout entries
    inside a larger one compare as unchanged, with those entries counted; another line, another outermost roundabout
    or a missing ``<net`` line never does."""
    lines = [f'<edge id="e{index}"/>' for index in range(data.draw(st.integers(1, 5)))]
    outer = [(frozenset({f"{index}1", f"{index}2", f"{index}3"}), frozenset({f"{index}a", f"{index}b", f"{index}c"}))
             for index in range(data.draw(st.integers(0, 2)))]
    inner = [(frozenset({sorted(nodes)[position]}), frozenset({sorted(edges)[position]}))
             for nodes, edges in outer for position in range(3)]
    subsets = [data.draw(st.lists(st.sampled_from(inner), unique=True)) if inner else [] for _ in range(2)]
    with tempfile.TemporaryDirectory() as folder:
        first, second = Path(folder) / "first.net.xml", Path(folder) / "second.net.xml"
        first.write_text(_net_text("pass 1", lines, first_program, [*outer, *subsets[0]]), encoding="utf-8")
        second.write_text(_net_text("pass 2", lines, second_program, [*subsets[1], *outer]), encoding="utf-8")
        same = _changes_outside_programs(first, second, {("t&1", "0")})
        assert (same["changed_line_count"], same["changed_roundabout_count"]) == (0, 0)
        assert same["contained_roundabout_entry_difference_count"] == len(set(subsets[0]) ^ set(subsets[1]))

        change = data.draw(st.sampled_from(["line", "rootless", *(["roundabout"] if outer else [])]))
        if change == "line":
            position = data.draw(st.integers(0, len(lines) - 1))
            other = [*lines[:position], '<edge id="other"/>', *lines[position + 1:]]
            second.write_text(_net_text("pass 2", other, second_program, [*outer, *subsets[1]]), encoding="utf-8")
        elif change == "rootless":
            for path, program, entries in ((first, first_program, subsets[0]), (second, second_program, subsets[1])):
                path.write_text(_net_text("pass", lines, program, [*outer, *entries], root="<net>"), encoding="utf-8")
        else:
            second.write_text(_net_text("pass 2", lines, second_program, [*outer[1:], *subsets[1]]), encoding="utf-8")
        changed = _changes_outside_programs(first, second, {("t&1", "0")})
        assert changed["changed_line_count"] + changed["changed_roundabout_count"] >= 1
        assert (changed["changed_roundabout_count"] >= 1) == (change == "roundabout")


@settings(max_examples=40)
@given(st.lists(st.tuples(st.text("abc", min_size=1, max_size=2), st.lists(st.integers(0, 90), max_size=4)),
                max_size=5, unique_by=lambda row: row[0]), st.integers(0, 200))
def test_long_cycles_are_exactly_the_programs_above_the_threshold(rows, threshold):
    """70eab035: every signal program is listed with the sum of its phase durations, and the programs for review are
    exactly those whose cycle is above the threshold; the network file is not changed."""
    root = ET.Element("net", version="1.20")
    for tl, durations in rows:
        logic = ET.SubElement(root, "tlLogic", id=tl, type="static", programID="0", offset="0")
        for seconds in durations:
            ET.SubElement(logic, "phase", duration=str(seconds), state="G")
    with tempfile.TemporaryDirectory() as folder:
        net = Path(folder) / "net.xml"
        ET.ElementTree(root).write(net, encoding="utf-8", xml_declaration=True)
        before = net.read_bytes()
        report = measure_tls_cycles(net, threshold_s=float(threshold))
        assert net.read_bytes() == before
    assert report["status"] == "measured" and report["controller_count"] == len(rows)
    assert {row["tl_id"]: row["cycle_s"] for row in report["cycles"]} == {tl: float(sum(d)) for tl, d in rows}
    assert sorted(row["tl_id"] for row in report["long_cycle_controllers"]) == sorted(
        tl for tl, durations in rows if sum(durations) > threshold)
    assert report["max_cycle_s"] == max((float(sum(d)) for _, d in rows), default=None)


def _crossing_net(states, durations, *, layer: bool) -> str:
    """A junction whose controller signals one road link, a crossing over that road and a crossing over a cycle track;
    the layer has neither the track nor its crossing."""
    lane = '<lane id="{0}_0" index="0" allow="{1}" length="10.00" shape="0.00,0.00 10.00,0.00"/>'
    edges = [("a", "A", "passenger"), ("b", "B", "passenger"), *([] if layer else [("p", "P", "bicycle")])]
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<net version="1.20">\n'
            '    <location netOffset="0.00,0.00" convBoundary="0,0,1,1" origBoundary="0,0,1,1" projParameter="!"/>\n'
            + "".join(f'    <edge id="{name}" from="J" to="{end}">{lane.format(name, allow)}</edge>\n'
                      for name, end, allow in edges)
            + '    <edge id=":J_c0" function="crossing" crossingEdges="a">' + lane.format(":J_c0", "pedestrian") + "</edge>\n"
            + ("" if layer else '    <edge id=":J_c1" function="crossing" crossingEdges="p">'
               + lane.format(":J_c1", "pedestrian") + "</edge>\n")
            + '    <tlLogic id="J" type="static" programID="0" offset="0">\n'
            + "".join(f'        <phase duration="{seconds}" state="{state}"/>\n' for seconds, state in zip(durations, states))
            + "    </tlLogic>\n"
            + '    <junction id="J" type="traffic_light" x="0.00" y="0.00" shape="0.00,0.00 1.00,1.00"/>\n'
            + '    <connection from="a" to="b" fromLane="0" toLane="0" tl="J" linkIndex="0" dir="s" state="O"/>\n'
            + '    <connection from=":J_w0" to=":J_c0" fromLane="0" toLane="0" tl="J" linkIndex="1" dir="s" state="M"/>\n'
            + ("" if layer else '    <connection from=":J_w1" to=":J_c1" fromLane="0" toLane="0" tl="J" linkIndex="2" '
               'dir="s" state="M"/>\n')
            + "</net>\n")


@settings(max_examples=30)
@given(st.lists(st.tuples(st.integers(1, 30), st.text("Gr", min_size=3, max_size=3)), min_size=1, max_size=4),
       st.sampled_from(["none", "write", "native", "copy"]),
       st.sampled_from([OSError(5, "input/output error"), PermissionError(13, "the layer is open elsewhere"),
                        FileNotFoundError(2, "the folder is gone")]))
def test_a_restore_puts_the_master_timeline_back_and_keeps_the_first_cut_when_a_file_cannot_be_written(phases, fails,
                                                                                                    error):
    """20694fc7, 0eb9a7e6: when a second conversion loads the cut master program, the layer becomes that conversion
    and shows the master's signal on every retained link; when the program file, the conversion or the final copy
    raises an OSError the layer file stays the first cut byte for byte, the restore is ``blocked`` as
    ``signal_restore_not_written`` and the master is never written."""
    durations, states = [seconds for seconds, _ in phases], [state for _, state in phases]
    replanned = [state[0] + ("r" if state[1] == "G" else "G") for state in states]
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder)
        source, candidate, kept_file = output / "master.net.xml", output / "vehicle.net.xml", output / "kept-edges.txt"
        source.write_text(_crossing_net(states, durations, layer=False), encoding="utf-8")
        first_cut = _crossing_net(replanned, durations, layer=True)
        candidate.write_text(first_cut, encoding="utf-8")
        kept_file.write_text("a\nb\n", encoding="utf-8")
        master_bytes = source.read_bytes()
        conversion = {"attempts": [{"output": {"path": str(candidate), "sha256": file_sha256(candidate)}}],
                      "prepared": {"path": str(source)}}
        report = {"native_attempts": []}

        def native(prepared, keep, proposal, *, netconvert_binary, timeout_seconds, tllogic_file):
            if fails == "native":
                raise error
            logic = ET.parse(tllogic_file).getroot().find("tlLogic")
            loaded = [phase.get("state") for phase in logic.findall("phase")]
            Path(proposal).write_text(_crossing_net(loaded, [phase.get("duration") for phase in logic.findall("phase")],
                                                    layer=True), encoding="utf-8")
            return None, {"command": {}}, True

        patches = [mock.patch.object(network_layers, "run_native_keep", side_effect=native)]
        if fails == "write":
            patches.append(mock.patch.object(network_layers, "_write_signal_restore", side_effect=error))
        if fails == "copy":
            patches.append(mock.patch.object(network_layers, "copy_file_atomic", side_effect=error))
        for patch in patches:
            patch.start()
        try:
            identity = _restore_signal_programs(source, output, kept_file, candidate, conversion, report, {"a", "b"},
                                                netconvert_binary="netconvert", timeout_seconds=1.0)
        finally:
            for patch in patches:
                patch.stop()
        restore = identity["signal_restore"]
        assert source.read_bytes() == master_bytes
        assert restore["status"] in _EXPLORE_WORDS and identity["status"] in _EXPLORE_WORDS
        if fails == "none":
            assert restore["status"] == "measured" and restore["restored"]["replaced_first_cut"]
            assert identity["changed_timeline_controllers"] == [] and "review_reason" not in identity
            layer_phases = network_layers._net_inventory(candidate)["programs"][("J", "0")]["phases"]
            for index in (0, 1):
                assert _per_second(layer_phases, index) == _per_second(list(zip(durations, states)), index)
        else:
            assert (restore["status"], restore["reason"]) == ("blocked", "signal_restore_not_written")
            assert restore["error"].startswith(type(error).__name__)
            assert candidate.read_text(encoding="utf-8") == first_cut
            assert identity["changed_timeline_controllers"] == [["J", "0"]]
            assert not restore.get("restored", {}).get("replaced_first_cut", False)
            assert (identity["status"], identity["review_reason"]) == ("measured", "crossing_signal_timelines_replanned")


_VEHICLE_TOKENS = ("passenger", "vehicle", "car", "bus", "service", "access", "passenger_plus_service")
_BICYCLE_TOKENS = ("bicycle", "bike", "bikeway", "cycleway")
_PEDESTRIAN_TOKENS = ("pedestrian", "walk", "footway")
_TOKEN = st.sampled_from([*_VEHICLE_TOKENS, *_BICYCLE_TOKENS, *_PEDESTRIAN_TOKENS])


def _spelled(draw, tokens):
    """The tokens as a caller may write them: any case, spaces, hyphens, as a list or one comma separated text."""
    words = [draw(st.sampled_from([token, token.upper(), f" {token} ", token.replace("_", "-")])) for token in tokens]
    return words if draw(st.booleans()) else draw(st.sampled_from([",", ";", ", "])).join(words)


@given(st.lists(_TOKEN, min_size=1, max_size=5), st.data())
def test_planned_layers_follow_the_requested_modes_however_they_are_spelled(tokens, data):
    """8fe7703c, 70eab035: the multimodal profile and master are planned exactly when a bicycle or pedestrian mode is
    requested, a vehicle layer exactly when a vehicle mode is requested or no other mode is, the primary layer is one
    of the planned layers, and order, case and separators of the request do not matter."""
    plan = derive_network_plan(traffic_layers=_spelled(data.draw, tokens))
    modes = [mode for mode, names in (("bicycle", _BICYCLE_TOKENS), ("pedestrian", _PEDESTRIAN_TOKENS))
             if set(tokens) & set(names)]
    vehicle = bool(set(tokens) & set(_VEHICLE_TOKENS)) or not modes
    assert plan["multimodal_modes"] == modes
    assert plan["netconvert_profile"] == ("multimodal" if modes else "vehicle_core")
    assert plan["network_layers"] == ["multimodal"] * bool(modes) + ["vehicle"] * vehicle
    assert plan["primary_network_layer"] == ("vehicle" if vehicle else "multimodal")
    assert plan["primary_network_layer"] in plan["network_layers"]
    again = derive_network_plan(traffic_layers=_spelled(data.draw, data.draw(st.permutations(tokens))))
    assert {key: again[key] for key in ("multimodal_modes", "netconvert_profile", "network_layers")} == {
        key: plan[key] for key in ("multimodal_modes", "netconvert_profile", "network_layers")}
    assert resolve_network_layers(None, tokens) == plan["network_layers"]


@given(st.lists(_TOKEN, max_size=4), st.lists(st.sampled_from(["multimodal", "vehicle", "bicycle", "all"]), max_size=3),
       st.data())
def test_requested_network_layers_are_written_only_with_their_modes_and_unknown_layers_are_refused(tokens, requested,
                                                                                                 data):
    """38650f7b, 70eab035: a requested layer list is returned sorted and without repeats when every layer is known
    and has its modes in the traffic layers, and refused otherwise; without a request the planned layers are taken."""
    has_modes = {"vehicle": bool(set(tokens) & set(_VEHICLE_TOKENS)),
                 "multimodal": bool(set(tokens) & {*_BICYCLE_TOKENS, *_PEDESTRIAN_TOKENS})}
    traffic = _spelled(data.draw, tokens)
    if not requested:
        layers = resolve_network_layers(data.draw(st.sampled_from([None, "", []])), traffic)
        assert layers and set(layers) <= set(NETWORK_LAYER_OPTIONS)
        assert all(has_modes[layer] for layer in layers) or layers == ["vehicle"]
        assert has_modes["multimodal"] == ("multimodal" in layers)
        return
    valid = all(layer in NETWORK_LAYER_OPTIONS and has_modes[layer] for layer in requested)
    try:
        layers = resolve_network_layers(_spelled(data.draw, requested), traffic)
    except ValueError:
        assert not valid
    else:
        assert valid and layers == sorted(set(requested))
