"""Property tests of the scoped native conversion (core/local_network_conversion.py, core/internal_ownership.py and
the format restoration in core/junction_rebuild/restoration.py): one property per fixed bug."""
from __future__ import annotations

import hashlib
import json
import tempfile
import xml.etree.ElementTree as ET
from copy import deepcopy
from pathlib import Path

import pytest
from hypothesis import assume, given, settings, strategies as st
from shapely.geometry import LineString

from astra_sumo.core.internal_ownership import resolve_internal_ownership
from astra_sumo.core.junction_rebuild.restoration import _restore_source_net_metadata
from astra_sumo.core.local_network_conversion import (
    DEFAULT_GEOMETRY_PRECISION,
    legacy_additive_edit_scope,
    legacy_edge_edit_scope,
    loaded_turn_permissions,
    local_conversion_input,
    merge_local_conversion,
    prepare_permission_preserving_input,
    run_scoped_native_conversion,
    streamed_loaded_turn_permissions,
    with_geometry_precision,
    with_loaded_turn_permissions,
)
from astra_sumo.core.network_calibration import centerline_overlap_metrics
from astra_sumo.core.osm_access import _permission_attributes_for_version, _permission_set

_VERSIONS = ("1.1", "1.9", "1.20", "1.27")
_MODES = ("passenger", "bus", "bicycle", "pedestrian", "tram", "rail_urban", "subway", "rail_fast", "cable_car")
_FULL_REASONS = {"coordinate_frame_not_declared", "no_incident_ordinary_roads", "controller_spans_edit_boundary",
                 "no_retained_ordinary_context_road", "bidirectional_pair_exceeds_context",
                 "unresolved_prohibition_references", "prohibition_references_absorbed_road",
                 "prohibition_references_rewritten_road", "prohibition_references_destructive_edit"}


@st.composite
def _declarations(draw):
    """The permission attributes of one lane or connection."""
    style = draw(st.sampled_from(("open", "allow", "disallow", "closed")))
    if style == "open":
        return {}
    if style == "closed":
        return {"disallow": "all"}
    return {style: " ".join(draw(st.lists(st.sampled_from(_MODES), min_size=1, max_size=4, unique=True)))}


@st.composite
def _networks(draw, *, versions=_VERSIONS, signals=True):
    """A small loaded network in SUMO element order. Turns run through chains of 0 to 2 internal lanes whose names
    carry the prefix of any junction, not necessarily the one that references them.

    Returns the root and the facts it was built from: roads {id: (from, to, lane declarations)}, internal
    {edge id: owning junction} and nodes."""
    nodes = [f"J{index}" for index in range(draw(st.integers(3, 6)))]
    roads = {}
    for index in range(draw(st.integers(2, 8))):
        start = draw(st.sampled_from(nodes))
        end = draw(st.sampled_from([node for node in nodes if node != start]))
        roads[f"e{index}"] = (start, end, [draw(_declarations()) for _ in range(draw(st.integers(1, 2)))])
    turns = [(first, second) for first in roads for second in roads if roads[first][1] == roads[second][0]]
    chosen = draw(st.lists(st.sampled_from(turns), unique=True, max_size=8)) if turns else []
    internal, permissions, rows, controllers = {}, {}, [], set()
    for first, second in chosen:
        row = {"from": first, "to": second, "fromLane": str(draw(st.integers(0, len(roads[first][2]) - 1))),
               "toLane": str(draw(st.integers(0, len(roads[second][2]) - 1))), **draw(_declarations())}
        if signals and draw(st.integers(0, 3)) == 0:
            row.update(tl=draw(st.sampled_from(("tlA", "tlB"))), linkIndex=str(len(rows)))
            controllers.add(row["tl"])
        chain = []
        for _ in range(draw(st.integers(0, 2))):
            name = f":{draw(st.sampled_from(nodes))}_{len(internal)}"
            internal[name] = roads[first][1]
            permissions[name] = draw(_declarations())
            chain.append(name)
        if chain:
            row["via"] = chain[0] + "_0"
        rows.append(row)
        for position, name in enumerate(chain):
            follow = {"from": name, "to": second, "fromLane": "0", "toLane": row["toLane"]}
            if position + 1 < len(chain):
                follow["via"] = chain[position + 1] + "_0"
            rows.append(follow)
    root = ET.Element("net", version=draw(st.sampled_from(versions)))
    ET.SubElement(root, "location", netOffset="0.00,0.00", convBoundary="0.00,0.00,100.00,100.00", projParameter="!")
    for name in internal:
        edge = ET.SubElement(root, "edge", id=name, function="internal")
        ET.SubElement(edge, "lane", id=name + "_0", index="0", speed="13.89", length="5.00", shape="0.00,0.00 5.00,0.00",
                      **permissions[name])
    for name, (start, end, lanes) in roads.items():
        edge = ET.SubElement(root, "edge", {"id": name, "from": start, "to": end, "priority": "1"})
        for index, declaration in enumerate(lanes):
            ET.SubElement(edge, "lane", id=f"{name}_{index}", index=str(index), speed="13.89", length="50.00",
                          shape="0.00,0.00 50.00,0.00", **declaration)
    for name in sorted(controllers):
        program = ET.SubElement(root, "tlLogic", id=name, type="static", programID="0", offset="0")
        ET.SubElement(program, "phase", duration="30", state="G")
    for position, node in enumerate(nodes):
        incoming = [f"{name}_{index}" for name, (_, end, lanes) in roads.items() if end == node for index in range(len(lanes))]
        owned = [name + "_0" for name, owner in internal.items() if owner == node]
        junction = ET.SubElement(root, "junction", id=node, type="priority", x=f"{position * 20}.00", y="0.00",
                                 incLanes=" ".join(incoming), intLanes=" ".join(owned), shape="0.00,0.00 1.00,1.00")
        for index in range(len(owned)):
            ET.SubElement(junction, "request", index=str(index), response="0", foes="0")
    for row in rows:
        ET.SubElement(root, "connection", row)
    pairs = [f"{first}->{second}" for first, second in chosen]
    if len(pairs) >= 2:
        for _ in range(draw(st.integers(0, 2))):
            ET.SubElement(root, "prohibition", prohibitor=draw(st.sampled_from(pairs)), prohibited=draw(st.sampled_from(pairs)))
    if draw(st.integers(0, 3)) == 0:
        ring = draw(st.lists(st.sampled_from(sorted(roads)), min_size=1, max_size=3, unique=True))
        ET.SubElement(root, "roundabout", nodes=" ".join(sorted({roads[name][1] for name in ring})), edges=" ".join(ring))
    return root, {"roads": roads, "internal": internal, "nodes": nodes}


@st.composite
def _scoped_networks(draw, **options):
    """A network with an edit scope: some junctions and every ordinary road that touches one of them."""
    root, facts = draw(_networks(**options))
    nodes = draw(st.sets(st.sampled_from(facts["nodes"]), min_size=1, max_size=3))
    edges = {name for name, (start, end, _) in facts["roads"].items() if start in nodes or end in nodes}
    return root, facts, nodes, edges


def _turn_owner(row, facts) -> str:
    """The junction a connection belongs to, from the facts the network was generated from."""
    name = row.get("from")
    return facts["internal"][name] if name in facts["internal"] else facts["roads"][name][1]


def _spelled(rows) -> list[bytes]:
    return [ET.tostring(row) for row in rows]


def _file_bytes(root) -> bytes:
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


# --- internal_ownership.py -----------------------------------------------------------------------------------------

@given(_networks(), st.booleans())
def test_internal_lanes_belong_to_the_junction_that_references_them_whatever_they_are_called(net, by_path_only):
    """6791bd69: an internal edge and its lanes belong to the junction that lists them or whose movement runs
    through them, also when their name carries another junction's prefix and when no junction lists them."""
    root, facts = net
    if by_path_only:
        for junction in root.findall("junction"):
            junction.set("intLanes", "")
    before = ET.tostring(root)
    ownership = resolve_internal_ownership(root)
    assert ET.tostring(root) == before
    assert ownership["edge"] == facts["internal"]
    assert ownership["lane"] == {name + "_0": owner for name, owner in facts["internal"].items()}
    assert ownership["junction"] == {}


@given(_networks(), st.randoms(use_true_random=False))
def test_internal_ownership_does_not_change_when_internal_objects_are_renamed(net, random):
    """6791bd69: renaming every internal edge and lane consistently (to names without any junction prefix, or to
    each other's names) gives the same owners under the new names."""
    root, facts = net
    names = sorted(facts["internal"])
    targets = [f":opaque{index}" for index in range(len(names))] if random.random() < 0.5 else random.sample(names, len(names))
    renamed = dict(zip(names, targets))
    lanes = {old + "_0": new + "_0" for old, new in renamed.items()}
    copy = deepcopy(root)
    for edge in copy.findall("edge"):
        if edge.get("id") in renamed:
            edge.set("id", renamed[edge.get("id")])
            edge.find("lane").set("id", edge.get("id") + "_0")
    for junction in copy.findall("junction"):
        junction.set("intLanes", " ".join(lanes[value] for value in junction.get("intLanes").split()))
    for row in copy.findall("connection"):
        row.set("from", renamed.get(row.get("from"), row.get("from")))
        if row.get("via"):
            row.set("via", lanes[row.get("via")])
    ownership = resolve_internal_ownership(copy)
    assert ownership["edge"] == {renamed[name]: owner for name, owner in facts["internal"].items()}


@given(st.lists(st.sampled_from(("A", "B", "A_B", "A_B_C")), min_size=1, max_size=4, unique=True),
       st.sampled_from((":A_0", ":A_B_0", ":A_B_C_1", ":B_2_3", ":C_0", ":A_B_C_D_0")))
def test_an_unreferenced_internal_edge_has_an_owner_only_when_its_name_fits_one_junction(nodes, name):
    """6791bd69: without any reference the name is only a fallback: an internal edge gets an owner when exactly one
    junction id is a prefix of its name, and stays unknown (None) when several or none are."""
    root = ET.Element("net")
    for node in nodes:
        ET.SubElement(root, "junction", id=node)
    edge = ET.SubElement(root, "edge", id=name, function="internal")
    ET.SubElement(edge, "lane", id=name + "_0")
    body = name[1:]
    fitting = {node for node in nodes if body.startswith(node + "_") and "_" in body[len(node):]}
    owner = resolve_internal_ownership(root)["edge"][name]
    assert owner == (next(iter(fitting)) if len(fitting) == 1 else None)


# --- local_network_conversion.py: geometry precision -----------------------------------------------------------------

_TOKENS = st.sampled_from(("netconvert", "-s", "source.net.xml", "--sumo-net-file", "--output-file", "out.net.xml", "-o",
                           "--plain-output-prefix", "true", "--precision", "--precision=8", "2", "--precision.geo", "--no-warnings"))


@given(st.lists(_TOKENS, min_size=1, max_size=10))
def test_geometry_precision_is_added_once_and_never_replaces_the_callers_value(command):
    """e98554a1, f384a107, 292c1ac9, 3c5c32dd: every native command gets the shared geometry precision exactly once, placed
    before the output option so the output path stays its value; a command that names a precision is returned as
    it is; the caller's list is not changed and a second application changes nothing."""
    before = list(command)
    actual = with_geometry_precision(command)
    assert command == before
    explicit = any(value == "--precision" or value.startswith("--precision=") for value in command)
    if explicit:
        assert actual == command
    else:
        at = actual.index("--precision")
        assert actual[at + 1] == str(DEFAULT_GEOMETRY_PRECISION) == "6"
        assert actual[:at] + actual[at + 2:] == command
        assert at == (command.index("--output-file") if "--output-file" in command else 1)
    if "--output-file" in command and command.index("--output-file") + 1 < len(command):
        assert actual[actual.index("--output-file") + 1] == command[command.index("--output-file") + 1]
    assert with_geometry_precision(actual) == actual


# --- local_network_conversion.py: loaded turn permissions --------------------------------------------------------------

def _reference_loaded(root) -> dict:
    """The classes that can drive each ordinary movement: the union over its internal paths of the classes every
    lane of the path admits."""
    version = root.get("version", "0.0")
    classes, keys, internal = {}, {}, set()
    for edge in root.findall("edge"):
        for ordinal, lane in enumerate(edge.findall("lane")):
            classes[lane.get("id")] = _permission_set(lane.attrib, network_version=version)
            keys[edge.get("id"), str(ordinal)] = lane.get("id")
            if edge.get("function") == "internal":
                internal.add(lane.get("id"))
    rows = root.findall("connection")

    def walk(current, last, depth):
        if current == last:
            return set(classes[last])
        if current not in internal or depth > 8:
            return set()
        reached = set()
        for row in rows:
            if keys.get((row.get("from"), row.get("fromLane"))) == current and keys.get((row.get("to"), row.get("toLane"))) == last:
                reached |= walk(row.get("via") or last, last, depth + 1)
        return reached & classes[current]

    result = {}
    for row in rows:
        first, last = keys[row.get("from"), row.get("fromLane")], keys[row.get("to"), row.get("toLane")]
        if first not in internal and last not in internal:
            key = (row.get("from"), int(row.get("fromLane")), row.get("to"), int(row.get("toLane")))
            result[key] = classes[first] & walk(row.get("via") or last, last, 0)
    return result


@given(_networks())
def test_loaded_turn_permissions_are_the_classes_that_pass_every_lane_of_a_movement(net):
    """4f2e5d8e, f77e8eea: the loaded access of an ordinary movement is what its lanes admit along the complete
    internal chain, read with the network's format version, not what its connection row declares."""
    root, _ = net
    before = ET.tostring(root)
    assert loaded_turn_permissions(root) == _reference_loaded(root)
    assert ET.tostring(root) == before


@given(_networks())
def test_the_prepared_native_input_declares_the_loaded_access_of_every_turn(net):
    """4f2e5d8e, f77e8eea: in the input prepared for native re-import every ordinary turn declares, together with
    its two road lanes, exactly its loaded access; a turn that already did keeps its spelling; lanes and the source
    tree are not changed; preparing twice changes nothing more."""
    root, _ = net
    before = ET.tostring(root)
    loaded = loaded_turn_permissions(root)
    prepared = with_loaded_turn_permissions(root)
    assert ET.tostring(root) == before
    version = root.get("version")
    lanes = {(edge.get("id"), ordinal): _permission_set(lane.attrib, network_version=version)
             for edge in root.findall("edge") for ordinal, lane in enumerate(edge.findall("lane"))}
    assert _spelled(prepared.findall("edge")) == _spelled(root.findall("edge"))
    for original, row in zip(root.findall("connection"), prepared.findall("connection")):
        key = (row.get("from"), int(row.get("fromLane")), row.get("to"), int(row.get("toLane")))
        if key not in loaded:
            assert row.attrib == original.attrib
            continue
        ends = lanes[key[0], key[1]] & lanes[key[2], key[3]]
        assert _permission_set(row.attrib, network_version=version) & ends == loaded[key]
        if _permission_set(original.attrib, network_version=version) & ends == loaded[key]:
            assert row.attrib == original.attrib
    assert ET.tostring(with_loaded_turn_permissions(prepared)) == ET.tostring(prepared)
    assert loaded_turn_permissions(prepared) == loaded


@settings(max_examples=40)
@given(_networks())
def test_the_streamed_preparation_writes_the_tree_preparation_and_never_the_source(net):
    """4f2e5d8e, f77e8eea: preparing a network file gives the loaded access of the tree reading; the prepared file
    is written only when a declaration changes and then holds the tree preparation byte for byte; the source file
    keeps its bytes."""
    root, _ = net
    with tempfile.TemporaryDirectory() as folder:
        source, prepared = Path(folder) / "source.net.xml", Path(folder) / "prepared.net.xml"
        source.write_bytes(_file_bytes(root))
        original = source.read_bytes()
        classes, version = streamed_loaded_turn_permissions(source)
        assert version == root.get("version") and classes == loaded_turn_permissions(root)
        record = prepare_permission_preserving_input(source, prepared)
        assert source.read_bytes() == original
        assert record["source"] == {"path": str(source.resolve()), "sha256": hashlib.sha256(original).hexdigest()}
        expected = with_loaded_turn_permissions(root)
        changed = ET.tostring(expected) != ET.tostring(root)
        assert record["preparation"] == ("reconciled" if changed else "unchanged")
        assert prepared.exists() is changed
        if changed:
            assert prepared.read_bytes() == _file_bytes(expected)
            assert record["sha256"] == hashlib.sha256(prepared.read_bytes()).hexdigest() and record["path"] == str(prepared.resolve())
            assert len(record["reconciled_connections"]) == sum(
                a.attrib != b.attrib for a, b in zip(root.findall("connection"), expected.findall("connection")))
        else:
            assert record["sha256"] == record["source"]["sha256"] and record["reconciled_connections"] == []


@given(_declarations(), st.sampled_from(_VERSIONS + ("0.0",)), st.sampled_from(_VERSIONS + ("0.0", None)))
def test_a_permission_declaration_means_the_same_classes_in_the_target_format(declaration, source_version, target_version):
    """721a5eb7: a declaration moved from one network format to another admits the same classes there as it did in
    its own format, and keeps its spelling when the two formats already read it alike."""
    moved = _permission_attributes_for_version(declaration, source_version=source_version, target_version=target_version)
    meant = _permission_set(declaration, network_version=source_version)
    assert _permission_set(moved, network_version=target_version) == meant
    if _permission_set(declaration, network_version=target_version) == meant:
        assert moved == declaration


@given(_networks(), st.sampled_from(_VERSIONS), st.lists(st.sampled_from(("a", "b", "c", "d")), unique=True, max_size=4),
       st.lists(st.sampled_from(("a", "b", "c", "x")), unique=True, max_size=4), st.booleans())
def test_restoring_the_source_format_keeps_what_every_permission_means(net, incoming, source_types, target_types, respelled):
    """721a5eb7: giving a native result the header and types of its source keeps the classes every lane and
    connection admits (read before with the native version, after with the source version), restores every source
    type first and in source order, leaves the source unchanged and reports no change the second time."""
    source, _ = net
    target = deepcopy(source)
    target.set("version", incoming)
    target.set("junctionCornerDetail", "5")
    for position, name in enumerate(source_types):
        source.insert(1 + position, ET.Element("type", id=name, priority="3", speed="13.89"))
    for position, name in enumerate(target_types):
        speed = "13.890" if respelled else "13.89"
        target.insert(1 + position, ET.Element("type", id=name, priority="3", speed=speed))
    before = ET.tostring(source)
    rows = [row for row in target.iter() if row.tag in {"lane", "connection"}]
    meant = [_permission_set(row.attrib, network_version=incoming) for row in rows]
    report = _restore_source_net_metadata(source, target)
    assert ET.tostring(source) == before
    assert target.attrib == source.attrib
    assert [_permission_set(row.attrib, network_version=source.get("version")) for row in rows] == meant
    restored = [row.get("id") for row in target.findall("type")]
    assert set(restored) == set(source_types) | set(target_types)
    if report["restored_type_ids"]:
        assert restored[:len(source_types)] == source_types
        assert _spelled(target.findall("type")[:len(source_types)]) == _spelled(source.findall("type"))
    else:
        assert all(name in target_types for name in source_types) and not (respelled and source_types)
    again = _restore_source_net_metadata(source, target)
    assert again["changed"] is False and again["restored_type_ids"] == [] and again["translated_permission_declarations"] == []


# --- local_network_conversion.py: the local input -----------------------------------------------------------------------

@given(_scoped_networks(), st.booleans(), st.booleans())
def test_a_local_input_is_closed_over_its_references_and_leaves_the_source_alone(case, preserve, adjacent):
    """6756584c, b0d168bd, 4ac0db1b: a local native input holds every road of the edit, names only roads, lanes
    and controllers it holds itself, keeps exactly the prohibitions whose roads it holds, closes every roundabout
    it touches, and is built without changing the source tree. The outcome is local or a named full-network
    fallback."""
    root, facts, nodes, edges = case
    before = ET.tostring(root)
    subset, record = local_conversion_input(root, set(nodes), set(edges), preserve_turn_permissions=preserve,
                                            rebuild_adjacent_junctions=adjacent)
    assert ET.tostring(root) == before
    assert record["status"] in {"local", "full_network"}
    if subset is None:
        assert record["status"] == "full_network" and record["reason"] in _FULL_REASONS
        return
    held = {edge.get("id") for edge in subset.findall("edge")}
    lanes = {lane.get("id") for edge in subset.findall("edge") for lane in edge.findall("lane")}
    ordinary = held - set(facts["internal"])
    native = set(record.get("native_rebuild_junction_ids", nodes))
    assert edges <= ordinary == set(record["context_edge_ids"]) and record["converted_normal_edge_count"] == len(ordinary)
    assert held - ordinary == {name for name, owner in facts["internal"].items() if owner in native}
    ends = {facts["roads"][name][side] for name in ordinary for side in (0, 1)}
    assert record["context_junction_ids"] == sorted(ends)
    assert ends <= {junction.get("id") for junction in subset.findall("junction")}
    assert _spelled(subset.findall("location")) == _spelled(root.findall("location"))
    for row in subset.findall("connection"):
        assert row.get("from") in held and row.get("to") in held and row.get("via") in lanes | {None}
    for junction in subset.findall("junction"):
        assert set((junction.get("incLanes") + " " + junction.get("intLanes")).split()) <= lanes
    assert {row.get("tl") for row in subset.findall("connection")} - {None} <= {row.get("id") for row in subset.findall("tlLogic")}
    for ring in root.findall("roundabout"):
        members = set(ring.get("edges").split())
        assert members <= ordinary or not members & ordinary
    expected = [row for row in root.findall("prohibition")
                if all(name in ordinary for field in ("prohibitor", "prohibited") for name in row.get(field).split("->"))]
    assert _spelled(subset.findall("prohibition")) == _spelled(expected)


@given(_scoped_networks(), st.sampled_from(("unknown->e0", "e0", "e0->e1->e0", "")))
def test_an_unresolved_prohibition_never_yields_a_local_input(case, reference):
    """b0d168bd: a right-of-way constraint that names an unknown road or is not a pair of roads cannot be kept in
    a local input, so the conversion falls back to the full network instead of dropping it."""
    root, _, nodes, edges = case
    ET.SubElement(root, "prohibition", prohibitor=reference, prohibited="e0->e1")
    subset, record = local_conversion_input(root, set(nodes), set(edges))
    assert subset is None and record["status"] == "full_network"
    assert record["reason"] in {"unresolved_prohibition_references", "controller_spans_edit_boundary", "no_incident_ordinary_roads"}


@given(_scoped_networks(), st.booleans())
def test_a_controller_across_the_edit_boundary_forces_the_full_network_in_any_native_context(case, adjacent):
    """cc54a927, b38801a6: a signal controller with turns inside and outside the edit junctions always forces the
    full network and is named, also when adjacent junctions are rebuilt; otherwise the adjacent rebuild covers the
    ends of every edited road, and only junctions outside the native rebuild lose their requests and get a fixed
    shape."""
    root, facts, nodes, edges = case
    assume(edges)
    owners = {}
    for row in root.findall("connection"):
        if row.get("tl"):
            owners.setdefault(row.get("tl"), set()).add(_turn_owner(row, facts))
    crossing = sorted(name for name, group in owners.items() if group & nodes and group - nodes)
    subset, record = local_conversion_input(root, set(nodes), set(edges), rebuild_adjacent_junctions=adjacent)
    if crossing:
        assert subset is None and record["reason"] == "controller_spans_edit_boundary"
        assert set(crossing) <= set(record["controller_ids"])
        if not adjacent:
            assert record["controller_ids"] == crossing
        return
    if subset is None:
        assert record["reason"] in _FULL_REASONS
        return
    native = set(record.get("native_rebuild_junction_ids", nodes))
    if adjacent:
        assert native == nodes | {facts["roads"][name][side] for name in edges for side in (0, 1)}
    assert all(not (group & native and group - native) for group in owners.values())
    assert record["controller_ids"] == sorted(name for name, group in owners.items() if group & nodes)
    for junction in subset.findall("junction"):
        source = root.find(f"junction[@id='{junction.get('id')}']")
        if junction.get("id") in native:
            assert _spelled(junction.findall("request")) == _spelled(source.findall("request"))
            assert junction.get("customShape") is None
        else:
            assert junction.find("request") is None and junction.get("customShape") == "true"


@given(_scoped_networks(signals=False), st.data())
def test_a_join_records_its_aliases_and_the_roads_it_absorbs(case, data):
    """4ac0db1b: a join inside the edit records every member junction under its joined id and absorbs exactly the
    ordinary roads whose two ends fall into the same group."""
    root, facts, nodes, edges = case
    members = sorted(data.draw(st.sets(st.sampled_from(sorted(nodes)), min_size=1)))
    subset, record = local_conversion_input(root, set(nodes), set(edges), join_groups={"joined": members})
    assume(subset is not None)
    assert record["junction_aliases"] == {node: "joined" for node in members}
    assert record["absorbed_edge_ids"] == sorted(name for name, (start, end, _) in facts["roads"].items()
                                                 if start in members and end in members)
    assert "joined" in record["controller_ids"]


# --- local_network_conversion.py: the merge ---------------------------------------------------------------------------

@given(_scoped_networks(), st.randoms(use_true_random=False))
def test_merging_an_unchanged_native_result_gives_the_source_in_source_order(case, random):
    """2c245f06, a2786bae: merging a native result that changed nothing returns every road, controller, junction,
    prohibition and roundabout of the source, byte for byte and in source order, whatever order the native file has;
    the turns of the edit follow the other turns in native order, because that order numbers the junction requests.
    Neither tree is changed."""
    root, facts, nodes, edges = case
    subset, record = local_conversion_input(root, set(nodes), set(edges), preserve_turn_permissions=False)
    assume(subset is not None)
    native = deepcopy(subset)
    rows = list(native)
    random.shuffle(rows)
    native[:] = rows
    before, native_before = ET.tostring(root), ET.tostring(native)
    merged = merge_local_conversion(root, native, record)
    assert ET.tostring(root) == before and ET.tostring(native) == native_before
    for tag in ("edge", "tlLogic", "junction", "prohibition", "roundabout"):
        assert _spelled(merged.findall(tag)) == _spelled(root.findall(tag))
    expected = [row for row in root.findall("connection") if _turn_owner(row, facts) not in nodes]
    expected += [row for row in native.findall("connection") if _turn_owner(row, facts) in nodes]
    assert _spelled(merged.findall("connection")) == _spelled(expected)
    assert [child.tag for child in merged] == [child.tag for child in root]
    assert list(map(float, merged.find("location").get("convBoundary").split(","))) == [0.0, 0.0, 100.0, 100.0]
    again = merge_local_conversion(merged, native, record)
    assert _spelled(again) == _spelled(merged)


@given(_scoped_networks(), st.sampled_from(_VERSIONS), st.booleans())
def test_a_merge_takes_native_elements_only_inside_the_edit_and_appends_new_roads(case, native_version, add_road):
    """2c245f06, 91b11eba, 721a5eb7: after a merge an element comes from the native result exactly when it is a
    road, junction, turn or controller of the edit; everything else is the source element, byte for byte. A
    declared new road follows the source roads. A native lane keeps the classes it admitted in the native format."""
    root, facts, nodes, edges = case
    edges = set(edges)
    endpoints = None
    if add_road:
        start = sorted(nodes)[0]
        endpoints = {"created": {"from": start, "to": next(node for node in facts["nodes"] if node != start)}}
        edges.add("created")
    subset, record = local_conversion_input(root, set(nodes), set(edges), preserve_turn_permissions=False,
                                            edge_endpoints=endpoints)
    assume(subset is not None)
    assert subset.find("edge[@id='created']") is None
    native = deepcopy(subset)
    native.set("version", native_version)
    for row in native:
        row.set("native", "1")
    if add_road:
        road = ET.SubElement(native, "edge", {"id": "created", "native": "1", **endpoints["created"]})
        ET.SubElement(road, "lane", id="created_0", index="0", disallow="rail_urban")
    before = ET.tostring(root)
    merged = merge_local_conversion(root, native, record)
    assert ET.tostring(root) == before
    assert [edge.get("id") for edge in merged.findall("edge")] == [edge.get("id") for edge in root.findall("edge")] + (
        ["created"] if add_road else [])
    inside_edges = edges | {name for name, owner in facts["internal"].items() if owner in nodes}
    sources = {tag: {ET.tostring(row) for row in root.findall(tag)} for tag in ("edge", "junction", "tlLogic", "connection")}
    for row in merged:
        if row.tag == "edge":
            inside = row.get("id") in inside_edges
        elif row.tag == "junction":
            inside = row.get("id") in nodes
        elif row.tag == "connection":
            inside = _turn_owner(row, facts) in nodes
        elif row.tag == "tlLogic":
            inside = row.get("id") in record["controller_ids"]
        else:
            continue
        assert (row.get("native") == "1") is inside
        if not inside:
            assert ET.tostring(row) in sources[row.tag]
    native_lanes = {lane.get("id"): lane for edge in native.findall("edge") for lane in edge.findall("lane")}
    for edge in merged.findall("edge"):
        if edge.get("native") == "1":
            for lane in edge.findall("lane"):
                assert _permission_set(lane.attrib, network_version=root.get("version")) == _permission_set(
                    native_lanes[lane.get("id")].attrib, network_version=native_version)


@given(_scoped_networks(), st.sampled_from(("missing_road", "extra_road", "moved_end", "duplicate_junction", "duplicate_turn",
                                            "duplicate_controller", "other_frame", "no_frame")), st.data())
def test_a_merge_refuses_a_native_result_that_changed_more_than_the_edit(case, fault, data):
    """91b11eba, a2786bae, a8f6c010: a merge raises ValueError when the native result lost or gained an ordinary
    road, moved a road end that was not declared, repeats a junction, turn or controller of the edit, or uses
    another coordinate frame; the same frame spelled differently is accepted. The source is never changed."""
    root, facts, nodes, edges = case
    subset, record = local_conversion_input(root, set(nodes), set(edges), preserve_turn_permissions=False)
    assume(subset is not None)
    native = deepcopy(subset)
    native.find("location").set("netOffset", "0,-0.0")
    before = ET.tostring(root)
    merge_local_conversion(root, native, record)
    ordinary = [edge for edge in native.findall("edge") if edge.get("id") in facts["roads"]]
    if fault == "missing_road":
        native.remove(data.draw(st.sampled_from(ordinary)))
    elif fault == "extra_road":
        ET.SubElement(native, "edge", {"id": "unplanned", "from": "J0", "to": "J1"})
    elif fault == "moved_end":
        edge = data.draw(st.sampled_from(ordinary))
        side = data.draw(st.sampled_from(("from", "to")))
        edge.set(side, "elsewhere")
    elif fault == "other_frame":
        native.find("location").set("netOffset", "0.00,0.01")
    elif fault == "no_frame":
        native.remove(native.find("location"))
    else:
        tag = {"duplicate_junction": "junction", "duplicate_turn": "connection", "duplicate_controller": "tlLogic"}[fault]
        inside = [row for row in native.findall(tag) if (
            row.get("id") in nodes if tag == "junction" else _turn_owner(row, facts) in nodes if tag == "connection"
            else row.get("id") in record["controller_ids"])]
        assume(inside)
        native.append(deepcopy(data.draw(st.sampled_from(inside))))
    with pytest.raises(ValueError):
        merge_local_conversion(root, native, record)
    assert ET.tostring(root) == before


# --- local_network_conversion.py: files of one native run --------------------------------------------------------------

def _folder_bytes(folder: Path) -> dict:
    return {path.name: path.read_bytes() for path in sorted(folder.iterdir())}


@settings(max_examples=40)
@given(_scoped_networks(), st.sampled_from(("success", "fail_partial", "fail_no_output", "raise", "bad_merge", "source_drift")))
def test_a_native_run_keeps_source_bytes_and_separate_snapshots_whatever_the_native_program_does(case, outcome):
    """8e702635, 5befeebd, ed0db24b, 338b769a, 64442b66, 89aa27d2: one scoped native run reads the source once and
    never writes it; the native program gets a saved input (the source bytes or the source-derived subset) and writes
    to a saved native output, both separate from the requested output; the requested output exists only after a
    complete run and merge; every failure, exception or source change leaves a conversion record; a second run into
    the same folder is refused without touching a file."""
    root, _, nodes, edges = case
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder).resolve()
        source, output = folder / "source.net.xml", folder / "candidate.net.xml"
        original = _file_bytes(root)
        source.write_bytes(original)
        parsed = ET.fromstring(original)
        subset, _ = local_conversion_input(parsed, set(nodes), set(edges))
        if subset is None:
            prepared = with_loaded_turn_permissions(parsed)
            expected_input = original if ET.tostring(prepared) == ET.tostring(parsed) else _file_bytes(prepared)
        else:
            expected_input = _file_bytes(subset)
        local = subset is not None
        calls, written = [], {}

        def native(command, *, cwd, timeout_seconds):
            calls.append(list(command))
            given_input = Path(command[command.index("--sumo-net-file") + 1])
            target = Path(command[command.index("--output-file") + 1])
            assert given_input.read_bytes() == expected_input and not target.exists()
            if outcome == "raise":
                raise RuntimeError("native crash")
            if outcome == "source_drift":
                source.write_bytes(original + b"<!-- drift -->")
            if outcome == "fail_no_output":
                return {"returncode": 1, "status": "fail"}
            content = given_input.read_bytes()
            if outcome == "fail_partial":
                content = b"partial native output"
            elif outcome == "bad_merge":
                changed = ET.fromstring(content)
                ET.SubElement(changed, "edge", {"id": "unplanned", "from": "J0", "to": "J1"})
                content = _file_bytes(changed)
            target.write_bytes(content)
            written["native"] = content
            return {"returncode": 1 if outcome == "fail_partial" else 0, "status": "fail" if outcome == "fail_partial" else "pass"}

        arguments = dict(command=["netconvert", "--sumo-net-file", str(source), "--output-file", str(output)],
                         mutable_nodes=set(nodes), mutable_edges=set(edges), output_dir=folder, prefix="run",
                         timeout_seconds=1, command_runner=native)
        raised = RuntimeError if outcome == "raise" else ValueError if outcome == "bad_merge" and local else None
        record = None
        if raised:
            with pytest.raises(raised):
                run_scoped_native_conversion(**arguments)
        else:
            _, record = run_scoped_native_conversion(**arguments)
        command = calls[0]
        input_file = folder / f"run.{'local' if local else 'full'}-input.net.xml"
        raw = folder / f"run.{'native-local-output' if local else 'native-output'}.net.xml"
        failure = folder / "run.conversion-record.json"
        assert len(calls) == 1 and arguments["command"][2] == str(source)
        assert command[command.index("--sumo-net-file") + 1] == str(input_file)
        assert command[command.index("--output-file") + 1] == str(raw)
        assert command[command.index("--precision") + 1] == "6"
        assert input_file.read_bytes() == expected_input
        assert source.read_bytes() == (original + b"<!-- drift -->" if outcome == "source_drift" else original)
        assert raw.exists() is ("native" in written)
        if raw.exists():
            assert raw.read_bytes() == written["native"]
        complete = outcome in {"success", "source_drift"} or outcome == "bad_merge" and not local
        assert output.exists() is complete
        assert failure.exists() is (not complete or outcome == "source_drift")
        if failure.exists():
            saved = json.loads(failure.read_text(encoding="utf-8"))
            assert saved["status"] == ("source_changed" if outcome == "source_drift" else "failed")
            assert saved["local_conversion"]["source"]["sha256"] == hashlib.sha256(original).hexdigest()
            assert saved["local_conversion"]["input"]["sha256"] == hashlib.sha256(expected_input).hexdigest()
            assert (saved["exception"] or {}).get("type") == (raised.__name__ if raised else None)
        if record is not None:
            assert record["source"] == {"path": str(source), "sha256": hashlib.sha256(original).hexdigest()}
            assert record["input"] == {"path": str(input_file), "sha256": hashlib.sha256(expected_input).hexdigest()}
            assert record["source_unchanged"] is (outcome != "source_drift")
            assert record.get("native_output", {}).get("status") == (
                None if outcome == "fail_no_output" else "incomplete" if outcome == "fail_partial" else "complete")
            assert ("merged_proposal" in record) is (complete and local)
            if complete and local:
                proposal = Path(record["merged_proposal"]["path"])
                assert proposal not in {output, raw, input_file, source} and proposal.read_bytes() == output.read_bytes()
                assert record["merged_proposal"]["sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()
            elif complete:
                assert output.read_bytes() == raw.read_bytes()
        files = _folder_bytes(folder)
        with pytest.raises(ValueError):
            run_scoped_native_conversion(**arguments)
        assert _folder_bytes(folder) == files and len(calls) == 1


@settings(max_examples=40)
@given(_scoped_networks(), st.sampled_from(("source", "input", "native_output", "existing", "junction", "controller", "signal")))
def test_a_native_run_is_refused_before_it_starts_when_its_output_or_join_id_is_taken(case, collision):
    """64442b66, 4ac0db1b, 8e702635: a run whose requested output is the source, the saved input, the saved native
    output or an existing file, or whose join id is already a junction, a controller program or a controller named
    by a turn, raises ValueError before the native program runs and before any file is written."""
    root, _, nodes, edges = case
    if collision in {"controller", "signal"}:
        row = ET.SubElement(root, "connection", {"from": "e0", "to": "e1", "fromLane": "0", "toLane": "0", "tl": "taken"})
        if collision == "controller":
            del row.attrib["tl"]
            root.insert(1, ET.Element("tlLogic", id="taken", programID="0"))
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder).resolve()
        source = folder / "source.net.xml"
        source.write_bytes(_file_bytes(root))
        local = local_conversion_input(ET.fromstring(source.read_bytes()), set(nodes), set(edges))[0] is not None
        output, groups = folder / "candidate.net.xml", None
        if collision == "source":
            output = source
        elif collision == "input":
            output = folder / f"run.{'local' if local else 'full'}-input.net.xml"
        elif collision == "native_output":
            output = folder / f"run.{'native-local-output' if local else 'native-output'}.net.xml"
        elif collision == "existing":
            output.write_bytes(b"earlier candidate")
        else:
            groups = {"J0" if collision == "junction" else "taken": sorted(nodes)}
        files = _folder_bytes(folder)

        def native(command, **options):
            raise AssertionError("the native program must not run")

        with pytest.raises(ValueError):
            run_scoped_native_conversion(command=["netconvert", "--sumo-net-file", str(source), "--output-file", str(output)],
                                         mutable_nodes=set(nodes), mutable_edges=set(edges), output_dir=folder, prefix="run",
                                         timeout_seconds=1, join_groups=groups, command_runner=native)
        assert _folder_bytes(folder) == files


# --- local_network_conversion.py: scopes of legacy native inputs ----------------------------------------------------------

@settings(max_examples=40)
@given(_networks(), st.sampled_from(("delete_edge", "merge_edges")), st.data())
def test_a_native_road_list_binds_the_roads_and_junctions_of_a_destructive_edit(net, kind, data):
    """89aa27d2: the scope of a legacy deletion or geometry merge is read from its native road list: the targets are
    the listed roads (or, for a merge, the roads not listed), the junctions are their ends and the mutable roads are
    every ordinary road at those junctions; an unknown road, a second list or a disabled merge is refused."""
    root, facts = net
    roads = sorted(facts["roads"])
    listed = data.draw(st.sets(st.sampled_from(roads), min_size=0 if kind == "merge_edges" else 1, max_size=len(roads)))
    targets = set(listed) if kind == "delete_edge" else set(roads) - set(listed)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "roads.txt"
        path.write_text("\n".join(sorted(listed)) + "\n\n", encoding="utf-8")
        option = "--remove-edges.input-file" if kind == "delete_edge" else "--geometry.remove.keep-edges.input-file"
        command = ["netconvert", option, str(path)] + (["--geometry.remove", "true"] if kind == "merge_edges" else [])
        before = ET.tostring(root)
        if not targets:
            with pytest.raises(ValueError):
                legacy_edge_edit_scope(root, kind, command)
            return
        nodes, mutable, found = legacy_edge_edit_scope(root, kind, command)
        assert ET.tostring(root) == before and found == targets
        assert nodes == {facts["roads"][name][side] for name in targets for side in (0, 1)}
        assert mutable == {name for name, (start, end, _) in facts["roads"].items() if start in nodes or end in nodes}
        assert targets <= mutable
        with pytest.raises(ValueError):
            legacy_edge_edit_scope(root, kind, command + [option, str(path)])
        with pytest.raises(ValueError):
            legacy_edge_edit_scope(root, "merge_edges", ["netconvert", "--geometry.remove.keep-edges.input-file", str(path),
                                                         "--geometry.remove", "false"])
        path.write_text("\n".join(sorted(listed) + ["unknown"]), encoding="utf-8")
        with pytest.raises(ValueError):
            legacy_edge_edit_scope(root, kind, command)


@settings(max_examples=40)
@given(_networks(), st.sampled_from((None, "existing_road", "internal_name", "unknown_junction", "modifies_node", "far_crossing")),
       st.data())
def test_plain_additions_bind_new_roads_and_crossings_to_existing_junctions(net, fault, data):
    """ab5bfb46, b38801a6: the scope of a legacy addition is read from its plain inputs: every added road is new and
    joins existing junctions, every crossing lies at a junction its roads meet; the junctions are those ends and
    crossing nodes, the mutable roads are the added roads and every ordinary road at those junctions. An input that
    would change an existing road, use an unknown junction or carry any other element is refused."""
    root, facts = net
    nodes = facts["nodes"]
    added = {f"new{index}": {"from": data.draw(st.sampled_from(nodes)), "to": data.draw(st.sampled_from(nodes))}
             for index in range(data.draw(st.integers(0, 2)))}
    crossing_road = data.draw(st.sampled_from(sorted(facts["roads"])))
    crossing_node = facts["roads"][crossing_road][data.draw(st.sampled_from((0, 1)))]
    with_crossing = data.draw(st.booleans()) or not added
    plain = ET.Element("edges")
    for name, ends in added.items():
        ET.SubElement(plain, "edge", {"id": name, **ends, "numLanes": "1"})
    crossings = ET.Element("connections")
    if with_crossing:
        ET.SubElement(crossings, "crossing", node=crossing_node, edges=crossing_road, priority="1")
    if fault == "existing_road":
        ET.SubElement(plain, "edge", {"id": crossing_road, "from": nodes[0], "to": nodes[1]})
    elif fault == "internal_name":
        ET.SubElement(plain, "edge", {"id": ":J0_9", "from": nodes[0], "to": nodes[1]})
    elif fault == "unknown_junction":
        ET.SubElement(plain, "edge", {"id": "stray", "from": nodes[0], "to": "nowhere"})
    elif fault == "modifies_node":
        ET.SubElement(crossings, "connection", {"from": crossing_road, "to": crossing_road})
    elif fault == "far_crossing":
        far = [node for node in nodes if node not in facts["roads"][crossing_road][:2]]
        assume(far)
        ET.SubElement(crossings, "crossing", node=far[0], edges=crossing_road)
    with tempfile.TemporaryDirectory() as folder:
        edge_file, crossing_file = Path(folder) / "plain.edg.xml", Path(folder) / "plain.con.xml"
        edge_file.write_bytes(_file_bytes(plain))
        crossing_file.write_bytes(_file_bytes(crossings))
        command = ["netconvert", "--edge-files", str(edge_file), "--connection-files", str(crossing_file)]
        before = ET.tostring(root)
        if fault:
            with pytest.raises(ValueError):
                legacy_additive_edit_scope(root, command)
            assert ET.tostring(root) == before
            return
        mutable_nodes, mutable_edges, endpoints, files = legacy_additive_edit_scope(root, command)
        assert ET.tostring(root) == before and endpoints == added
        assert files == [edge_file.resolve(), crossing_file.resolve()]
        assert mutable_nodes == {end for ends in added.values() for end in ends.values()} | ({crossing_node} if with_crossing else set())
        assert mutable_edges == set(added) | {name for name, (start, end, _) in facts["roads"].items()
                                              if start in mutable_nodes or end in mutable_nodes}
        subset, record = local_conversion_input(root, mutable_nodes, mutable_edges, edge_endpoints=endpoints,
                                                rebuild_adjacent_junctions=True)
        if subset is not None:
            assert record.get("edge_endpoints", {}) == added and not set(added) & {edge.get("id") for edge in subset.findall("edge")}
            assert mutable_nodes <= set(record["native_rebuild_junction_ids"])


# --- network_calibration.py: coverage of a reference line ------------------------------------------------------------------

@given(st.integers(10, 200), st.integers(0, 100), st.integers(1, 100), st.integers(-150, 150), st.sampled_from((1.0, 2.5, 7.0)),
       st.booleans())
def test_a_partial_lane_reports_its_lateral_offset_and_its_missing_length_separately(length, start, part, offset, spacing, reverse):
    """3c5ae280: a lane that runs beside only part of a reference line has the lateral offset of that part, however
    short it is; the missing length appears as coverage; a lane against the expected direction or no lane at all
    gives no offset (unknown), never zero."""
    begin = length * start / 100
    end = min(float(length), begin + length * part / 100)
    assume(end - begin > 0.01)
    reference = LineString([(0.0, 0.0), (float(length), 0.0)])
    lane = [(begin, offset / 100), (end, offset / 100)]
    forward = centerline_overlap_metrics(reference, [lane[::-1] if reverse else lane], spacing)
    count = forward["coverage_sample_count"]
    assert abs(forward["reference_coverage"] - (end - begin) / length) <= 1 / count + 1e-9
    assert abs(forward["covered_reference_length_m"] + forward["uncovered_reference_length_m"] - length) <= 1e-9
    if forward["reference_coverage"] > 0:
        assert abs(forward["mean_lateral_offset_m"] - abs(offset) / 100) <= 1e-9
        assert abs(forward["max_sampled_lateral_offset_m"] - abs(offset) / 100) <= 1e-9
    else:
        assert forward["mean_lateral_offset_m"] is None and forward["max_sampled_lateral_offset_m"] is None
    against = centerline_overlap_metrics(reference, [lane[::-1]], spacing, direction=1)
    empty = centerline_overlap_metrics(reference, [], spacing)
    for metrics in (against, empty):
        assert metrics["reference_coverage"] == 0 and metrics["mean_lateral_offset_m"] is None
        assert metrics["uncovered_reference_length_m"] == length
