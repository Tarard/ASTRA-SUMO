"""Property tests for fixed permission bugs behind `astra network verify-edit` and `astra network calibrate`.

Each test names the commit that fixed the bug and states the general rule the bug broke.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from hypothesis import given, strategies as st

from astra_sumo.core.connection_mode_audit import _MOTORIZED_MODES
from astra_sumo.core.network.network_permissions import _add_passenger_to_lane
from astra_sumo.core.network_edit_operations import _patch_permissions
from astra_sumo.core.osm_access import _MOTOR_MODES, _permission_set
from astra_sumo.core.source_movement_support import _modes

UNIVERSE = frozenset(_permission_set({}))
CLASSES = sorted(UNIVERSE)
# Deprecated spellings that native SUMO still reads, by the class they mean today.
DEPRECATED = {"emergency": "public_emergency", "authority": "public_authority", "army": "public_army",
              "bus": "public_transport", "truck": "transport", "tram": "lightrail", "rail_urban": "cityrail",
              "rail": "rail_slow"}
VERSIONS = [None, "0.13", "0.27", "1.0", "1.2", "1.3", "1.9", "1.19", "1.20", "1.27"]

class_lists = st.lists(st.sampled_from(CLASSES), max_size=8)
versions = st.sampled_from(VERSIONS)


@st.composite
def spelled(draw, classes):
    """One spelling of a class list: any order, repeats, deprecated names, extra blanks."""
    tokens = [DEPRECATED[name] if name in DEPRECATED and draw(st.booleans()) else name for name in classes]
    tokens += draw(st.lists(st.sampled_from(tokens), max_size=3)) if tokens else []
    tokens = draw(st.permutations(tokens))
    return draw(st.sampled_from([" ", "  "])).join(tokens)


@st.composite
def declarations(draw):
    """allow/disallow attributes as a saved lane or connection can carry them."""
    result = {}
    if draw(st.booleans()):
        result["allow"] = draw(st.one_of(st.just("all"), spelled(draw(class_lists))))
    if draw(st.booleans()):
        result["disallow"] = draw(st.one_of(st.just("all"), spelled(draw(class_lists))))
    return result


@given(classes=class_lists, data=st.data(), version=versions)
def test_permission_set_reads_classes_and_ignores_their_spelling(classes, data, version):
    """fa1f556d, 7d5edcf4: effective permissions are compared, never the spelling.

    Order, repeats and deprecated class names (public_transport, cityrail, ...) do not change the allowed set.
    """
    first, second = data.draw(spelled(classes)), data.draw(spelled(classes))
    for key in ("allow", "disallow"):
        assert _permission_set({key: first}, network_version=version) == \
            _permission_set({key: second}, network_version=version)
    if classes:
        assert _permission_set({"allow": first}, network_version=version) == set(classes)


@given(allowed=class_lists.filter(bool), denied=st.one_of(st.just("all"), class_lists.map(" ".join)),
       data=st.data(), version=versions)
def test_a_declared_allow_list_wins_over_disallow_in_every_format(allowed, denied, data, version):
    """fa1f556d, 7d5edcf4: native loading reads `allow` first; a `disallow` beside it and the file version change nothing."""
    allow = data.draw(spelled(allowed))
    assert _permission_set({"allow": allow, "disallow": denied}, network_version=version) == set(allowed)
    element = ET.Element("connection", {"allow": allow, "disallow": denied})
    assert _modes(element) == set(allowed) & _MOTORIZED_MODES
    assert _permission_set({"allow": "all", "disallow": denied}, network_version=version) == UNIVERSE


@given(denied=class_lists, data=st.data(), version=versions)
def test_disallow_matches_the_native_reading_of_each_network_version(denied, data, version):
    """fa1f556d: a `disallow` list means the complement, plus the classes that did not exist in that file version.

    Slow reference: before 1.3 rail_fast was not a class of its own and is denied with any list; before 1.20
    subway and cable_car were part of rail_urban. The current format denies exactly the listed classes.
    """
    text = data.draw(spelled(denied))
    expected = set(UNIVERSE) - set(denied)
    if denied and version is not None:
        number = tuple(int(part) for part in version.split("."))
        if number < (1, 3):
            expected.discard("rail_fast")
        if number < (1, 20) and "rail_urban" in denied:
            expected -= {"subway", "cable_car"}
    actual = _permission_set({"disallow": text}, network_version=version)
    assert actual == expected
    assert actual <= _permission_set({"disallow": text})
    assert _permission_set({"disallow": "all"}, network_version=version) == set()
    assert _modes(ET.Element("lane", {"disallow": text})) == (set(UNIVERSE) - set(denied)) & _MOTORIZED_MODES


@given(attributes=declarations(), source_version=versions, target_version=versions)
def test_patch_permissions_keep_the_source_meaning_in_any_target_format(attributes, source_version, target_version):
    """7d5edcf4, 39fac8c9: a lane or connection copied into a lane-count patch keeps its effective classes.

    The patch is read back as the same set whatever version the reading side assumes, so a legacy `disallow`
    cannot widen or narrow when netconvert rewrites the file in the current format.
    """
    patch = _patch_permissions(attributes, source_version)
    assert set(patch) in ({"allow"}, {"disallow"})
    assert _permission_set(patch, network_version=target_version) == \
        _permission_set(attributes, network_version=source_version)


@given(attributes=declarations(), version=versions)
def test_service_passenger_addition_adds_passenger_and_nothing_else(attributes, version):
    """fa1f556d: adding passenger to a service lane keeps every other restriction of the source format.

    A lane that already allows passenger, or carries no motorized class, is not touched; otherwise the new
    set is the old set plus passenger, read with the same version. Applying it twice changes nothing more.
    """
    lane = ET.Element("lane", {"id": "e_0", **attributes})
    before = _permission_set(lane.attrib, network_version=version)
    saved = dict(lane.attrib)
    changed = _add_passenger_to_lane(lane, network_version=version)
    assert changed == ("passenger" not in before and bool(before & _MOTOR_MODES))
    if not changed:
        assert dict(lane.attrib) == saved
    else:
        for reader in VERSIONS:
            assert _permission_set(lane.attrib, network_version=reader) == before | {"passenger"}
    again = dict(lane.attrib)
    assert _add_passenger_to_lane(lane, network_version=version) is False
    assert dict(lane.attrib) == again


@st.composite
def junction_networks(draw):
    """Roads into and out of one junction; lanes and turns carry permissions in the file's own format."""
    version = draw(st.sampled_from(["1.0", "1.9", "1.20"]))
    root = ET.Element("net", {"version": version})
    lanes = {}
    for name, first, last in (("in", "a", "j"), ("out", "j", "b")):
        edge = ET.SubElement(root, "edge", {"id": name, "from": first, "to": last})
        for index in range(draw(st.integers(1, 3))):
            attributes = draw(declarations())
            ET.SubElement(edge, "lane", {"id": f"{name}_{index}", "index": str(index), **attributes})
            lanes[f"{name}_{index}"] = _permission_set(attributes, network_version=version)
    pairs = [(a, b) for a in sorted(lanes) if a.startswith("in") for b in sorted(lanes) if b.startswith("out")]
    turns = draw(st.lists(st.sampled_from(pairs), unique=True, max_size=len(pairs)))
    for first, last in turns:
        ET.SubElement(root, "connection", {"from": "in", "fromLane": first[3:], "to": "out", "toLane": last[4:],
                                           **draw(declarations())})
    return root, lanes, turns


@given(case=junction_networks())
def test_boundary_access_uses_lane_permissions_of_the_file_format_only(case):
    """acaf1dd2: a loaded path carries the classes its lanes share; turn directives do not restrict it.

    Each connected lane pair has the intersection of both lanes' effective permissions, read in the version of
    the file, and pairs without a shared class are absent. Removing every allow or disallow from the
    connections changes nothing.
    """
    from astra_sumo.core.network.network_edit_applicability import _boundary_access

    root, lanes, turns = case
    incoming, outgoing, access = _boundary_access(root, {"j"})
    assert incoming == {lane for lane in lanes if lane.startswith("in")}
    assert outgoing == {lane for lane in lanes if lane.startswith("out")}
    assert access == {(a, b): lanes[a] & lanes[b] for a, b in turns if lanes[a] & lanes[b]}
    for row in root.findall("connection"):
        row.attrib.pop("allow", None)
        row.attrib.pop("disallow", None)
    assert _boundary_access(root, {"j"})[2] == access


FACILITY_MODES = ["pedestrian", "bicycle", "bicycle pedestrian", "passenger", "passenger bus", "bus"]


def _nonmotor_network(road, out, turns):
    root = ET.Element("net", {"version": "1.20"})
    for name, first, last, lanes in (("road", "a", "j", road), ("out", "j", "b", out)):
        edge = ET.SubElement(root, "edge", {"id": name, "from": first, "to": last})
        for index, allow in enumerate(lanes):
            ET.SubElement(edge, "lane", {"id": f"{name}_{index}", "index": str(index), "allow": allow})
    for first, last in turns:
        ET.SubElement(root, "connection", {"from": "road", "fromLane": str(first), "to": "out", "toLane": str(last)})
    return root


@given(road=st.lists(st.sampled_from(FACILITY_MODES), min_size=2, max_size=4),
       out=st.lists(st.sampled_from(FACILITY_MODES), min_size=1, max_size=3), data=st.data())
def test_nonmotor_access_follows_renumbered_lanes_and_reports_a_lost_junction_link(road, out, data):
    """36265b83: walking and cycling lanes keep their junction access through a lane-count edit.

    A candidate that removes one motor lane and renumbers the rest, with every surviving turn kept, passes and
    lists no change. When every turn of one retained walking or cycling lane is then dropped, that lane is
    reported with the access it lost. An unchanged network passes for any edit type.
    """
    from astra_sumo.core.network.network_nonmotor_access import compare_nonmotor_access

    pairs = [(a, b) for a in range(len(road)) for b in range(len(out)) if set(road[a].split()) & set(out[b].split())]
    turns = data.draw(st.lists(st.sampled_from(pairs), unique=True, max_size=len(pairs))) if pairs else []
    before = _nonmotor_network(road, out, turns)
    dedicated = {f"road_{index}" for index, allow in enumerate(road) if set(allow.split()) <= {"pedestrian", "bicycle"}}
    dedicated |= {f"out_{index}" for index, allow in enumerate(out) if set(allow.split()) <= {"pedestrian", "bicycle"}}
    same = compare_nonmotor_access(before, _nonmotor_network(road, out, turns), {
        "operation": {"operation": "set_lane_width", "params": {"lane_id": "road_0", "width_m": 3.0}},
        "mutable_edge_ids": ["road", "out"]})
    assert same["status"] == "pass" and not same["changes"] and same["checked_retained_lane_count"] == len(dedicated)
    motor = [index for index, allow in enumerate(road) if not set(allow.split()) <= {"pedestrian", "bicycle"}]
    if not motor:
        return
    removed = data.draw(st.sampled_from(motor))
    mapping = {old: new for new, old in enumerate(index for index in range(len(road)) if index != removed)}
    kept = [(mapping[a], b) for a, b in turns if a in mapping]
    plan = {"operation": {"operation": "set_lane_count", "params": {"edge_id": "road", "num_lanes": len(road) - 1,
                                                                    "remove_index": removed}},
            "mutable_edge_ids": ["road", "out"], "lane_index_mapping": {str(old): new for old, new in mapping.items()}}
    after = _nonmotor_network([road[index] for index in sorted(mapping)], out, kept)
    renumbered = compare_nonmotor_access(before, after, plan)
    assert renumbered["status"] == "pass" and not renumbered["changes"] and not renumbered["declared_removed_lane_ids"]
    assert renumbered["checked_retained_lane_count"] == len(dedicated)
    served = sorted({mapping[a] for a, b in turns if a in mapping and f"road_{a}" in dedicated
                     and set(road[a].split()) & set(out[b].split()) & {"pedestrian", "bicycle"}})
    if not served:
        return
    lane = data.draw(st.sampled_from(served))
    cut = _nonmotor_network([road[index] for index in sorted(mapping)], out, [turn for turn in kept if turn[0] != lane])
    lost = compare_nonmotor_access(before, cut, plan)
    assert lost["status"] == "fail"
    reported = {row["candidate_lane"]: row["reason"] for row in lost["changes"]}
    assert reported.get(f"road_{lane}") == "retained_nonmotor_junction_access_lost"
