"""Properties of the review helpers: traffic-effect ranking, structure tracing and screenshot registration.

Each test states the general rule behind one fixed bug or one reviewed guarantee; the docstring names the commit.
"""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET

import numpy as np
import pytest
from hypothesis import assume, given, settings, strategies as st
from PIL import Image
from pyproj import CRS, Transformer

from astra_sumo.core.image_registration import register_map_screenshot
from astra_sumo.core.network.network_structure_review import _combine, _structure, review_network_structures
from astra_sumo.core.traffic_effect_review import rank_traffic_effects

RELEASE_STATUS = {"pass", "review_required", "blocked", "not_applicable"}
CATEGORIES = ["path_endpoint_gap", "lane_rank_jump", "internal_path_mode_permission_empty", "destination_lane_merge",
              "ambiguous_target_lane_fanout", "crossed_lane_mapping", "new_unknown_rule", "x"]
finding_text = st.builds(lambda category, tail: f"connection_mode:{category}:{tail}",
                         st.sampled_from(CATEGORIES), st.integers(0, 3))
finding_lists = st.lists(finding_text, max_size=4)


@st.composite
def connection_audits(draw):
    junctions = []
    for index in range(draw(st.integers(0, 4))):
        junctions.append({"junction_id": f"j{index}", "connection_mode_audit": {
            "structural_failures": draw(finding_lists), "review_findings": draw(finding_lists)},
            "tls_link_binding_audit": {"structural_failures": [], "review_findings": []}})
    tls = {"structural_failures": draw(finding_lists), "review_findings": draw(finding_lists)}
    for key in tls:
        for text in tls[key]:
            if junctions and draw(st.booleans()):
                draw(st.sampled_from(junctions))["tls_link_binding_audit"][key].append(text)
    configuration = draw(finding_lists)
    structural = sum(len(j["connection_mode_audit"]["structural_failures"]) for j in junctions)
    review = sum(len(j["connection_mode_audit"]["review_findings"]) for j in junctions)
    return {"status": draw(st.sampled_from(["pass", "review_required", "fail", "blocked"])),
            "junctions": junctions, "tls_link_binding_audit": tls, "configuration_failures": configuration,
            "structural_failure_count": structural + len(tls["structural_failures"]) + len(configuration),
            "review_finding_count": review + len(tls["review_findings"])}


@st.composite
def safety_audits(draw):
    conflicts = [{"conflict_id": f"c{index}", "certainty": draw(st.sampled_from(["confirmed", "potential"])),
                  "movement_a_id": f"m{index}", "movement_b_id": f"m{index + 1}"}
                 for index in range(draw(st.integers(0, 3)))]
    findings = []
    for index in range(draw(st.integers(0, 6))):
        category = draw(st.sampled_from(["protected_green_movement_conflict", "movement_path_permission_empty",
                                         "permissive_conflict_without_yield_relation", "other"]))
        conflict = draw(st.sampled_from([None, "unknown"] + [row["conflict_id"] for row in conflicts]))
        findings.append({"category": category, "subject_id": f"m{draw(st.integers(0, 3))}", "severity": "safety",
                         "witness_signature": f"{category}:{draw(st.integers(0, 2))}",
                         "witness": {"conflict_id": conflict, "phase_index": index}})
    return {"status": draw(st.sampled_from(["pass", "review_required", "fail"])), "findings": findings,
            "conflict_graph": {"conflicts": conflicts}}


def _resolve(payload, pointer):
    for part in pointer.strip("/").split("/"):
        payload = payload[int(part)] if isinstance(payload, list) else payload[part]
    return payload


@given(connection_audits(), st.none() | safety_audits(), st.none() | safety_audits())
def test_traffic_effect_ranking_keeps_every_finding_exactly_once(connection, safety, parent):
    """6e4c31c9: the ranking is a regrouping. Every input finding is a member of exactly one group, its pointer
    resolves to the original record, the order is by priority and the status word stays in the release set."""
    before = copy.deepcopy((connection, safety, parent))
    owners = {f"m{index}": [f"j{index % 2}"] for index in range(5)}
    review = rank_traffic_effects(connection, safety=safety, owners=owners,
                                  parent_safety=parent if safety is not None else None)
    assert (connection, safety, parent) == before
    expected = (connection["structural_failure_count"] + connection["review_finding_count"]
                + (len(safety["findings"]) if safety else 0))
    members = [(row["audit"], row["pointer"]) for group in review["ranked_groups"] for row in group["members"]]
    assert len(members) == len(set(members)) == expected == review["input_finding_count"]
    assert review["grouped_finding_count"] == expected and review["lost_finding_count"] == 0
    assert sum(group["member_count"] for group in review["ranked_groups"]) == expected
    assert sum(review["priority_counts"].values()) == sum(review["effect_counts"].values()) == expected
    for group in review["ranked_groups"]:
        assert group["member_count"] == len(group["members"]) and 1 <= group["priority"] <= 5
        for row in group["members"]:
            original = _resolve(connection if row["audit"] == "connection" else safety, row["pointer"])
            category = original.split(":")[1] if isinstance(original, str) else original["category"]
            assert category == group["category"]
    priorities = [group["priority"] for group in review["ranked_groups"]]
    assert priorities == sorted(priorities)
    assert review["status"] in RELEASE_STATUS
    blocked = connection["status"] in {"fail", "blocked"} or (safety or {}).get("status") in {"fail", "blocked"}
    assert review["status"] == ("blocked" if blocked else "review_required" if expected else "pass")
    assert review["automatic_promotion_gate"] == "blocked" and review["false_alarm_rate"] is None
    if safety is not None and parent is not None:
        inherited = {row["witness_signature"] for row in parent["findings"]}
        present = sum(row["witness_signature"] in inherited for row in safety["findings"])
        assert review["parent_relation_counts"].get("present_in_parent", 0) == present


@given(connection_audits(), st.sampled_from(["structural_failure_count", "review_finding_count"]),
       st.integers(-3, 3).filter(bool))
def test_traffic_effect_ranking_rejects_a_count_that_does_not_match_the_findings(connection, key, delta):
    """6e4c31c9: a declared finding count that differs from the listed findings is refused instead of a silent
    loss or duplicate."""
    connection[key] += delta
    with pytest.raises(ValueError):
        rank_traffic_effects(connection)


@given(connection_audits(), st.randoms(use_true_random=False))
def test_traffic_effect_groups_do_not_depend_on_junction_order(connection, random):
    """6e4c31c9: the review groups (priority, effect, site, category, size) are the same for any order of the
    junction records."""
    def summary(payload):
        review = rank_traffic_effects(payload)
        return sorted((g["priority"], g["effect"], g["basis"], tuple(g["site_ids"]), g["category"],
                       g["original_severity"], g["member_count"]) for g in review["ranked_groups"]
                      if g["site_ids"]), review["priority_counts"], review["effect_counts"], review["status"]
    shuffled = copy.deepcopy(connection)
    random.shuffle(shuffled["junctions"])
    assert summary(shuffled) == summary(connection)


NO_VALUES = ["", "no", "false", "0", "No", "FALSE", "NO"]
STRUCTURE_KEYS = ["tunnel", "bridge", "covered", "indoor", "layer", "level"]
tag_values = st.sampled_from(NO_VALUES + ["yes", "Yes", "building_passage", "1", "-1", "viaduct", "true"])
structure_tags = st.dictionaries(st.sampled_from(STRUCTURE_KEYS + ["maxheight", "service"]), tag_values, max_size=5)


@given(structure_tags)
def test_structure_is_unspecified_exactly_when_no_structure_tag_is_active(tags):
    """17da1cd5: a road is drawn as a covered or layered structure exactly when a tunnel, bridge, covered, indoor,
    layer or level tag has a value other than a spelling of no; height and service tags alone never do."""
    active = {key for key in STRUCTURE_KEYS if tags.get(key, "").lower() not in {"", "no", "false", "0"}}
    state = _structure(tags)
    assert (state == "unspecified") == (not active)
    assert state in {"unspecified", "tunnel", "building_passage", "bridge", "covered", "layered", "mixed"}
    if active & {"tunnel", "bridge"}:
        assert state not in {"covered", "layered"}
    assert _structure({**tags, "maxheight": "3.2", "service": "parking_aisle"}) == state


@given(st.lists(st.sampled_from(["unspecified", "tunnel", "bridge", "covered", "layered", "mixed"]), min_size=1,
                max_size=5), st.randoms(use_true_random=False))
def test_combined_structure_is_order_free_and_never_hides_a_tagged_lane(states, random):
    """17da1cd5: the structure of a path or junction is the common state of its lanes, a transition when they
    differ and one is tagged, and unspecified only when none is tagged; lane order does not matter."""
    result = _combine(states)
    shuffled = list(states)
    random.shuffle(shuffled)
    assert _combine(shuffled) == result == _combine(states + states)
    assert (result == "unspecified") == (set(states) == {"unspecified"})
    assert result == (states[0] if len(set(states)) == 1 else "transition")


@st.composite
def structure_networks(draw):
    """A small saved network: ordinary edges, one internal lane per connection, optional broken references."""
    root = ET.Element("net")
    count = draw(st.integers(1, 4))
    for index in range(count):
        edge = ET.SubElement(root, "edge", id=f"e{index}", **{"from": f"n{index}", "to": f"n{(index + 1) % count}"})
        for key, value in draw(structure_tags).items():
            ET.SubElement(edge, "param", key=key, value=value)
        for lane in range(draw(st.integers(1, 2))):
            ET.SubElement(edge, "lane", id=f"e{index}_{lane}", index=str(lane))
    pairs = draw(st.lists(st.tuples(st.integers(0, count - 1), st.integers(0, count - 1), st.integers(0, 2),
                                    st.integers(0, 2)), unique=True, max_size=5))
    for number, (a, b, from_lane, to_lane) in enumerate(pairs):
        kind = draw(st.sampled_from(["direct", "via", "via", "missing_via", "cycle"]))
        attrs = {"from": f"e{a}", "to": f"e{b}", "fromLane": str(from_lane), "toLane": str(to_lane),
                 "dir": draw(st.sampled_from(["s", "t", "l"]))}
        if kind != "direct":
            attrs["via"] = f":i{number}_0" if kind != "missing_via" else f":gone{number}_0"
        ET.SubElement(root, "connection", attrs)
        if kind in {"via", "cycle"}:
            internal = ET.SubElement(root, "edge", id=f":i{number}", function="internal")
            ET.SubElement(internal, "lane", id=f":i{number}_0", index="0")
            onward = {"from": f":i{number}", "to": f"e{b}", "fromLane": "0", "toLane": str(to_lane), "dir": "s"}
            if kind == "cycle":
                onward["via"] = f":i{number}_0"
            ET.SubElement(root, "connection", onward)
    for index in range(count):
        ET.SubElement(root, "junction", id=f"n{index}", incLanes=f"e{(index - 1) % count}_0")
    return root


@given(structure_networks(), st.randoms(use_true_random=False))
def test_structure_review_accounts_for_every_road_connection_and_ignores_element_order(root, random):
    """17da1cd5, 3bda1e1a: every connection between ordinary roads is either traced as a chain or reported with a
    reason; an incomplete chain is always in the untraced list; the review does not change the tree and does not
    depend on the order of its elements."""
    before = ET.tostring(root)
    review = review_network_structures(root)
    assert ET.tostring(root) == before
    ordinary = {edge.get("id"): edge for edge in root.findall("edge") if edge.get("function") is None}
    lanes = {(key, str(index)) for key, edge in ordinary.items() for index, _ in enumerate(edge.findall("lane"))}
    road_connections = [c for c in root.findall("connection") if c.get("from") in ordinary and c.get("to") in ordinary]
    key = lambda c: (c.get("from"), c.get("to"), c.get("fromLane"), c.get("toLane"))  # noqa: E731
    record = lambda row: (row["from"], row["to"], row["fromLane"], row["toLane"])  # noqa: E731
    missing = [key(c) for c in road_connections
               if (c.get("from"), c.get("fromLane")) not in lanes or (c.get("to"), c.get("toLane")) not in lanes]
    chains = review["connection_chains"]
    assert sorted(map(record, chains)) == sorted(set(map(key, road_connections)) - set(missing))
    assert sorted(record(row) for row in review["untraced_connections"]
                  if row["reason"] == "missing_endpoint_lane") == sorted(missing)
    incomplete = sorted(record(row) for row in chains if not row["complete"])
    assert incomplete == sorted(record(row) for row in review["untraced_connections"]
                                if row["reason"] != "missing_endpoint_lane")
    for row in chains:
        assert all(via.startswith(":") for via in row["via_lane_ids"])
        if row["via"] is None:
            assert row["complete"] and row["via_lane_ids"] == []
    for edge_id, edge in ordinary.items():
        tags = {p.get("key"): p.get("value") for p in edge.findall("param")}
        for lane in edge.findall("lane"):
            assert review["lane_structures"][lane.get("id")] == _structure(tags)
    assert set(review["junction_structures"]) == {j.get("id") for j in root.findall("junction")}
    for row in review["turnarounds_requiring_review"]:
        assert row["status"] == "review_required" and row["structure"] != "unspecified"
    shuffled = ET.Element("net")
    children = list(root)
    random.shuffle(children)
    shuffled.extend(children)
    assert review_network_structures(shuffled) == review


@given(st.integers(1, 3), st.sampled_from(["missing", "empty", "duplicate"]))
def test_structure_review_refuses_missing_or_duplicate_edge_identifiers(count, fault):
    """17da1cd5: a network whose edge identifiers are absent, empty or repeated is refused, never traced."""
    root = ET.Element("net")
    for index in range(count):
        ET.SubElement(root, "edge", id=f"e{index}")
    ET.SubElement(root, "edge", {} if fault == "missing" else {"id": "" if fault == "empty" else "e0"})
    with pytest.raises(ValueError):
        review_network_structures(root)


WGS_TO_UTM = Transformer.from_crs(32632, 4326, always_xy=True)
UTM = CRS.from_epsg(32632)
linear_maps = st.tuples(st.floats(0.2, 2.0), st.floats(-0.15, 0.15), st.floats(-0.15, 0.15), st.floats(-2.0, -0.2))
pixel_points = st.tuples(st.integers(0, 60), st.integers(0, 40))


def _control_points(linear, pixels, roles):
    matrix, offset = np.array(linear).reshape(2, 2), np.array([500000.0, 5800100.0])
    return [{"id": str(index), "pixel": list(pixel), "role": role,
             "lon_lat": list(WGS_TO_UTM.transform(*(matrix @ np.array(pixel, dtype=float) + offset)))}
            for index, (pixel, role) in enumerate(zip(pixels, roles))]


@settings(max_examples=40)
@given(linear_maps, st.lists(pixel_points, max_size=4, unique=True), st.data())
def test_registration_recovers_an_exact_affine_map_and_never_fits_check_points(linear, extra, data):
    """840ebfc9: control points that follow one affine map are registered with zero residual and the fitted
    matrix is that map; moving a check point changes only the check residual, never the image, bounds or fit."""
    pixels = [(0, 0), (60, 0), (0, 40)] + [point for point in extra if point not in {(0, 0), (60, 0), (0, 40)}]
    roles = ["fit"] * 3 + [data.draw(st.sampled_from(["fit", "check"])) for _ in pixels[3:]]
    points = _control_points(linear, pixels, roles)
    image = Image.new("RGB", (60, 40), (71, 82, 93))
    registered, bounds, report = register_map_screenshot(image, UTM, points)
    assert np.asarray(report["pixel_to_projected_xy"])[:, :2] == pytest.approx(np.array(linear).reshape(2, 2), abs=1e-6)
    assert all(row["error_m"] < 1e-5 and row["error_px"] < 1e-4 for row in report["points"])
    assert report["fit"]["count"] + report["check"]["count"] == len(points)
    assert report["registered_north_up"] and not report["field_accuracy_established"]
    west, south, east, north = bounds
    assert west < east and south < north and registered.size == tuple(report["registered_size_px"])
    for x, y in report["source_footprint_projected_xy"]:
        assert west - 1e-6 <= x <= east + 1e-6 and south - 1e-6 <= y <= north + 1e-6
    checks = [index for index, role in enumerate(roles) if role == "check"]
    assume(checks)
    moved = copy.deepcopy(points)
    moved[checks[0]]["lon_lat"][0] += 0.0001
    again, same_bounds, altered = register_map_screenshot(image, UTM, moved)
    assert again.tobytes() == registered.tobytes() and same_bounds == bounds
    assert altered["fit"] == report["fit"] and altered["pixel_to_projected_xy"] == report["pixel_to_projected_xy"]
    assert altered["check"]["rmse_m"] > 1


@settings(max_examples=40)
@given(linear_maps, st.sampled_from(["collinear", "outside", "duplicate", "two_fit", "crop"]), st.integers(1, 30))
def test_registration_refuses_points_that_cannot_fix_the_map(linear, fault, amount):
    """840ebfc9: collinear or too few fit points, a point outside the screenshot, a repeated identifier or a crop
    outside the screenshot raise; no image is produced from an under-determined registration."""
    pixels, roles, crop = [(0, 0), (60, 0), (0, 40), (60, 40)], ["fit", "fit", "fit", "check"], None
    if fault == "collinear":
        pixels[2], roles[3] = (amount, 0), "fit"
        pixels[3] = (min(60, amount + 7), 0)
    elif fault == "outside":
        pixels[3] = (60 + amount, 40)
    elif fault == "two_fit":
        roles[2] = "check"
    elif fault == "crop":
        crop = (0, 0, 60 + amount, 40)
    points = _control_points(linear, pixels, roles)
    if fault == "duplicate":
        points[3]["id"] = points[amount % 3]["id"]
    with pytest.raises(ValueError):
        register_map_screenshot(Image.new("RGB", (60, 40)), UTM, points, crop)
