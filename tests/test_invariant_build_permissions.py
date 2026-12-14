"""Invariants of the lane permission sets and the static OSM access correction (``core/osm_access.py``,
``core/network/network_permissions.py``).

Each test names how its invariant was settled: PROVED-EXHAUSTIVE (the whole finite domain is enumerated),
TESTED (hypothesis, evidence only) or REFUTED (a counterexample exists and is pinned).
"""
from __future__ import annotations

import copy
import itertools
import xml.etree.ElementTree as ET

import pytest
from hypothesis import given, strategies as st
from sumolib.net.lane import SUMO_VEHICLE_CLASSES

from astra_sumo.core import osm_access as oa
from astra_sumo.core.network.network_permissions import (
    SERVICE_PASSENGER_POLICIES, _add_passenger_to_lane, _is_service_edge, _normalized_policy,
)

ALIASES = {"public_emergency": "emergency", "public_authority": "authority", "public_army": "army",
           "public_transport": "bus", "transport": "truck", "lightrail": "tram", "cityrail": "rail_urban",
           "rail_slow": "rail"}
UNIVERSE = frozenset(SUMO_VEHICLE_CLASSES) - ALIASES.keys()
VERSIONS = (None, "0.13", "1.2", "1.3", "1.19", "1.20", "1.27")
# The classes a network version reads differently, one motorized class, one that is not, and one alias.
CORE = ("rail_urban", "subway", "cable_car", "rail_fast", "passenger", "bicycle")
_CLASSES = st.frozensets(st.sampled_from(sorted(UNIVERSE)), max_size=6)
_DECLARATIONS = st.one_of(
    st.just({}), st.just({"allow": "all"}), st.just({"disallow": "all"}),
    _CLASSES.map(lambda classes: {"allow": " ".join(sorted(classes))} if classes else {}),
    _CLASSES.map(lambda classes: {"disallow": " ".join(sorted(classes))} if classes else {}))


def _declarations_over_core():
    for size in range(len(CORE) + 1):
        for classes in itertools.combinations(CORE, size):
            if classes:
                yield {"allow": " ".join(classes)}
                yield {"disallow": " ".join(classes)}
    yield from ({}, {"allow": "all"}, {"disallow": "all"}, {"allow": "all passenger"}, {"disallow": "all bicycle"})


# permission sets ----------------------------------------------------------------------------------------------

def test_the_vocabulary_is_sumos_without_the_deprecated_names():
    """PROVED-EXHAUSTIVE over SUMO's class names: each deprecated alias reads as its current class, and no
    current class is an alias."""
    assert oa._permission_set({}) == UNIVERSE and oa._permission_set({"allow": "all"}) == UNIVERSE
    assert oa._permission_set({"disallow": "all"}) == set()
    for alias, current in ALIASES.items():
        assert alias in SUMO_VEHICLE_CLASSES and current in UNIVERSE
        assert oa._permission_set({"allow": alias}) == {current}
        assert oa._permission_set({"disallow": alias}) == UNIVERSE - {current}
    for name in UNIVERSE:
        assert oa._permission_set({"allow": name}) == {name}
        assert oa._permission_set({"disallow": name}) == UNIVERSE - {name}


def test_allow_and_disallow_are_complements_and_allow_wins_over_every_core_declaration():
    """PROVED-EXHAUSTIVE over every subset of six classes (64) as an allow list and as a disallow list, for the
    current format: the two are complements within the vocabulary; an allow list is read alone whatever the
    disallow list says; an empty list declares nothing; order, repeats and spacing do not matter."""
    for size in range(len(CORE) + 1):
        for classes in itertools.combinations(CORE, size):
            listed = " ".join(classes)
            allowed = oa._permission_set({"allow": listed})
            assert oa._permission_set({"disallow": listed}) == UNIVERSE - set(classes)
            assert allowed == (set(classes) or UNIVERSE)
            if classes:
                assert allowed | oa._permission_set({"disallow": listed}) == UNIVERSE
                assert not allowed & oa._permission_set({"disallow": listed})
                assert oa._permission_set({"allow": listed, "disallow": "all"}) == allowed
                assert oa._permission_set({"allow": listed, "disallow": listed}) == allowed
                spaced = "  ".join(reversed(classes * 2)) + " "
                assert oa._permission_set({"allow": spaced}) == allowed


def test_an_older_format_denies_more_only_through_a_disallow_list():
    """PROVED-EXHAUSTIVE over every core declaration (131) x seven format versions: an allow list, ``all`` and an
    empty declaration read the same in every version; a disallow list of a format before 1.3 also denies
    rail_fast, and before 1.20 a denied rail_urban also denies subway and cable_car; nothing else changes, and an
    older format never allows more."""
    for declaration, version in itertools.product(_declarations_over_core(), VERSIONS):
        current = oa._permission_set(declaration)
        read = oa._permission_set(declaration, network_version=version)
        assert read <= current
        extra = set()
        if "allow" not in declaration and declaration.get("disallow") and "all" not in declaration["disallow"].split() \
                and version is not None:
            number = tuple(int(part) for part in version.split("."))
            if number < (1, 3):
                extra.add("rail_fast")
            if number < (1, 20) and "rail_urban" in declaration["disallow"].split():
                extra.update(("subway", "cable_car"))
        assert read == current - extra, (declaration, version)


def test_a_declaration_moved_between_formats_keeps_its_classes():
    """PROVED-EXHAUSTIVE over every core declaration (131) x 49 pairs of format versions: the translated
    declaration read in the target format allows exactly what the original allowed in the source format, holds
    only ``allow`` or ``disallow``, and translating into the same format changes nothing."""
    for declaration, source, target in itertools.product(_declarations_over_core(), VERSIONS, VERSIONS):
        wanted = oa._permission_set(declaration, network_version=source)
        moved = oa._permission_attributes_for_version(declaration, source_version=source, target_version=target)
        assert oa._permission_set(moved, network_version=target) == wanted, (declaration, source, target)
        assert set(moved) <= {"allow", "disallow"}
        if source == target:
            assert moved == declaration


@given(declaration=_DECLARATIONS, source=st.sampled_from(VERSIONS), target=st.sampled_from(VERSIONS))
def test_a_declaration_of_any_classes_moved_between_formats_keeps_its_classes(declaration, source, target):
    """TESTED: the same over declarations of up to six classes drawn from the whole vocabulary."""
    moved = oa._permission_attributes_for_version(declaration, source_version=source, target_version=target)
    assert oa._permission_set(moved, network_version=target) == oa._permission_set(declaration, network_version=source)


def test_a_name_outside_the_vocabulary_is_allowed_as_written():
    """REFUTED assumption: a permission set is a subset of SUMO's vocabulary. An unknown name in an allow list is
    returned as a class of its own; netconvert writes none."""
    assert oa._permission_set({"allow": "hovercraft"}) == {"hovercraft"}
    assert not oa._permission_set({"allow": "hovercraft"}) <= UNIVERSE


def test_removing_classes_removes_exactly_them():
    """PROVED-EXHAUSTIVE over every core declaration (131) x every subset of the six core classes (64) x two
    formats: the result allows exactly the original classes without the removed ones, removing nothing keeps the
    set, and removing twice is removing once."""
    subsets = [set(classes) for size in range(len(CORE) + 1) for classes in itertools.combinations(CORE, size)]
    for declaration, removed, version in itertools.product(_declarations_over_core(), subsets, ("1.19", "1.27")):
        before = oa._permission_set(declaration, network_version=version)
        result = oa._without_classes(declaration, removed, network_version=version)
        assert oa._permission_set(result, network_version=version) == before - removed, (declaration, removed)
        assert set(result) <= {"allow", "disallow"} and len(result) == 1
        again = oa._without_classes(result, removed, network_version=version)
        assert oa._permission_set(again, network_version=version) == before - removed


# service passenger policy -------------------------------------------------------------------------------------

def test_passenger_is_added_exactly_to_lanes_that_carry_a_motor_class():
    """PROVED-EXHAUSTIVE over every core declaration (131) plus one per motorized class: a lane gains passenger
    exactly when it lacks it and allows some motorized class; it loses nothing; a second call changes nothing;
    sidewalks, bike lanes and closed lanes keep their declaration."""
    declarations = list(_declarations_over_core()) + [{"allow": name} for name in sorted(oa._MOTOR_MODES)]
    for declaration in declarations:
        lane = ET.Element("lane", {"id": "e_0", **declaration})
        before = oa._permission_set(lane.attrib)
        changed = _add_passenger_to_lane(lane)
        after = oa._permission_set(lane.attrib)
        assert changed == ("passenger" not in before and bool(before & oa._MOTOR_MODES)), declaration
        assert after == (before | {"passenger"} if changed else before)
        if not changed:
            assert lane.attrib == {"id": "e_0", **declaration}
        assert _add_passenger_to_lane(lane) is False and oa._permission_set(lane.attrib) == after
    assert oa._MOTOR_MODES <= UNIVERSE and not {"bicycle", "pedestrian", "tram", "rail"} & oa._MOTOR_MODES


def test_the_policy_and_the_service_type_are_read_in_any_spelling():
    """PROVED-EXHAUSTIVE over the three policies x spellings, and the edge types tried: a policy is accepted in
    any casing and padding, nothing and blank mean ``sumo_default``, any other word raises; an edge is a service
    edge when its type is ``service`` or ends in ``.service``."""
    for policy in SERVICE_PASSENGER_POLICIES:
        for spelling in (policy, policy.upper(), f"  {policy}\n", policy.title()):
            assert _normalized_policy(spelling) == policy
    assert _normalized_policy(None) == _normalized_policy("") == "sumo_default"
    for word in ("allow", "sumo-default", "none", "reference match", " "):
        with pytest.raises(ValueError):
            _normalized_policy(word)
    for edge_type, expected in {"service": True, "highway.service": True, " Highway.Service ": True,
                                "highway.services": False, "service.residential": False, "": False,
                                "highway.service|railway.tram": False}.items():
        assert _is_service_edge(ET.Element("edge", {"type": edge_type})) is expected
    assert _is_service_edge(ET.Element("edge")) is False


# static OSM access --------------------------------------------------------------------------------------------

_VALUES = st.sampled_from(["no", "yes", "designated", "permissive", "official", "unknown", "private", "destination",
                           "delivery", "dismount", "use_sidepath", "hgv", "NO", " Yes ", "no @ (07:00-09:00)",
                           "delivery @ (Mo-Fr 06:00-10:00)", "no;delivery", "yes @ (", "two words", ""])
_SUFFIXES = st.sampled_from(["", ":forward", ":backward", ":conditional", ":signed", ":disabled", ":lanes",
                             ":forward:conditional"])
_TAGS = st.dictionaries(st.tuples(st.sampled_from(sorted(oa._ACCESS_KEYS)), _SUFFIXES).map("".join), _VALUES,
                        max_size=5)
_CLOSED = st.sampled_from([{"vehicle": "no"}, {"motor_vehicle": "no"}, {"motor_vehicle": "No "}])
_MODES = sorted(oa._MOTOR_MODES | {"bicycle", "scooter", "pedestrian"})


def _resolve(tags, declaration, keep=(), direction=None):
    return oa.resolve_static_osm_access(tags, declaration, keep_modes=keep, edge_direction=direction)


@given(tags=_TAGS, declaration=_DECLARATIONS, keep=st.frozensets(st.sampled_from(_MODES), max_size=2),
       direction=st.sampled_from([None, "forward", "backward"]))
def test_a_way_that_is_not_closed_to_vehicles_is_left_alone(tags, declaration, keep, direction):
    """TESTED: without ``vehicle=no`` or ``motor_vehicle=no`` the correction is not applicable and returns the
    declaration as it was, with no decision and nothing to review."""
    tags = {key: value for key, value in tags.items()
            if not (key in {"vehicle", "motor_vehicle"} and value.strip().lower() == "no")}
    result = _resolve(tags, declaration, keep, direction)
    assert result == {"status": "not_applicable", "attributes": declaration, "decisions": [], "review": []}


@given(tags=_TAGS, closed=_CLOSED, declaration=_DECLARATIONS, keep=st.frozensets(st.sampled_from(_MODES), max_size=2),
       direction=st.sampled_from([None, "forward", "backward"]), random=st.randoms(use_true_random=False))
def test_the_access_correction_changes_exactly_the_classes_its_decisions_name(tags, closed, declaration, keep,
                                                                             direction, random):
    """TESTED: on a closed way the status is ``pass`` or ``review_required`` (exactly when something is left to
    review); the inputs are not changed; a class is allowed afterwards exactly as its ``explicit_value`` decision
    says and otherwise as before; kept modes and classes outside the road modes never change; the result does
    not depend on the order of the tags; correcting the corrected declaration changes nothing."""
    tags = {**tags, **closed}
    tags_before, declaration_before = copy.deepcopy(tags), copy.deepcopy(declaration)
    result = _resolve(tags, declaration, keep, direction)
    assert tags == tags_before and declaration == declaration_before
    assert result["status"] == ("review_required" if result["review"] else "pass")
    native, corrected = oa._permission_set(declaration), oa._permission_set(result["attributes"])
    explicit = {row["mode"]: row["allowed"] for row in result["decisions"] if row["rule"] == "explicit_value"}
    assert len(explicit) == sum(row["rule"] == "explicit_value" for row in result["decisions"])
    for name in UNIVERSE:
        expected = explicit[name] if name in explicit else name in native
        assert (name in corrected) == expected, (name, result["attributes"])
    assert not set(explicit) & set(keep) and set(explicit) <= set(_MODES)
    assert [row["mode"] for row in result["decisions"]] == sorted(row["mode"] for row in result["decisions"])
    shuffled = list(tags.items())
    random.shuffle(shuffled)
    assert _resolve(dict(shuffled), declaration, keep, direction) == result
    again = _resolve(tags, result["attributes"], keep, direction)
    assert oa._permission_set(again["attributes"]) == corrected and again["status"] == result["status"]


def test_vehicle_no_alone_closes_every_road_mode_but_walking():
    """PROVED-EXHAUSTIVE over the two closing tags x every core declaration (131): ``vehicle=no`` leaves exactly
    the classes that are no road mode, plus pedestrians; ``motor_vehicle=no`` also leaves bicycles and scooters;
    each decided mode has one ``explicit_value`` decision and the status is ``pass``."""
    wheels = set(_MODES) - {"pedestrian"}
    for declaration in _declarations_over_core():
        native = oa._permission_set(declaration)
        closed = _resolve({"vehicle": "no"}, declaration)
        assert oa._permission_set(closed["attributes"]) == native - wheels and closed["status"] == "pass"
        assert sorted(row["mode"] for row in closed["decisions"]) == sorted(wheels)
        motor = _resolve({"motor_vehicle": "no"}, declaration)
        assert oa._permission_set(motor["attributes"]) == native - oa._MOTOR_MODES and motor["status"] == "pass"


def test_a_deprecated_class_name_survives_the_correction_it_should_not():
    """REFUTED: "a class is allowed afterwards exactly as its decision says" does not hold for an allow list
    written with a deprecated alias. ``allow="public_transport"`` reads as bus, the correction decides bus is
    not allowed on ``vehicle=no``, but it removes the name ``bus`` from the list and leaves the alias, so the
    corrected lane still allows buses. netconvert 1.x writes the current names, so only an old or hand-written
    network is affected; left as it is."""
    result = _resolve({"vehicle": "no"}, {"allow": "public_transport"})
    decided = {row["mode"]: row["allowed"] for row in result["decisions"]}
    assert decided["bus"] is False
    assert "bus" in oa._permission_set(result["attributes"])


def test_a_lane_with_both_lists_is_corrected_from_the_list_sumo_ignores():
    """REFUTED assumption: the correction starts from the classes the lane allows. With ``allow="all"`` and a
    disallow list (SUMO reads the allow list alone, so every class is allowed) the correction continues the
    disallow list, and a class no decision names (tram) ends up denied. netconvert never writes both lists."""
    declaration = {"allow": "all", "disallow": "tram"}
    assert "tram" in oa._permission_set(declaration)
    result = _resolve({"motor_vehicle": "no"}, declaration)
    assert "tram" not in oa._permission_set(result["attributes"])
    assert "tram" not in {row["mode"] for row in result["decisions"]}


# edge direction and conditional clauses -----------------------------------------------------------------------

def test_the_direction_of_an_edge_along_its_way_over_every_shape_of_id():
    """PROVED-EXHAUSTIVE over the shapes of id netconvert derives from a way (whole, split with ``#n``, reversed
    with ``-``, both) x ways whose id is a prefix of another: the direction is read only from an edge of that
    way, never from a way whose id merely starts the same."""
    for way in ("12", "123", "1"):
        assert oa._edge_direction(way, way) == "forward" == oa._edge_direction(f"{way}#0", way)
        assert oa._edge_direction(f"-{way}", way) == "backward" == oa._edge_direction(f"-{way}#12", way)
    for edge in ("123", "123#1", "-123", "-123#0", "12a", "12.5", "", "-", "#12", ":12_0", "cluster_12_13"):
        assert oa._edge_direction(edge, "12") is None, edge
    assert oa._edge_direction("12#1#2", "12") == "forward"


def test_a_way_with_a_negative_id_has_no_forward_edge():
    """REFUTED assumption: every edge of a way has a direction. A way with a negative id (an unsaved JOSM object;
    no download has one) gives a forward edge of the same name, which is read as the reverse of another way and
    gets no direction; only its reverse edge is recognized."""
    assert oa._edge_direction("-5", "-5") is None
    assert oa._edge_direction("--5", "-5") == "backward"
    assert oa._edge_direction("-5", "5") == "backward"


_WORDS = st.sampled_from(["no", "yes", "delivery", "destination", "private"])
_CONDITIONS = st.sampled_from(["", "(07:00-09:00)", "(Mo-Fr 06:00-10:00; Sa 08:00-12:00)", "wet", "(weight>7.5)"])


@given(clauses=st.lists(st.tuples(_WORDS, _CONDITIONS), min_size=1, max_size=4))
def test_conditional_clauses_read_back_what_was_written(clauses):
    """TESTED: clauses joined with ``;`` (semicolons inside parentheses belong to the condition) are read back as
    the same pairs."""
    text = ";".join(f"{value} @ {condition}" if condition else value for value, condition in clauses)
    assert oa._conditional_clauses(text) == clauses


def test_malformed_conditional_values_are_not_read():
    """PROVED-EXHAUSTIVE over the malformed shapes tried (unbalanced parentheses, a value of several words, an
    empty value, a second ``@``, an ``@`` without condition): the result is None, never a partial reading."""
    for text in ("no @ (07:00", "no @ 07:00)", ")(", "two words @ (a)", "", " ", "no;", ";no", "no @ a @ b", "no @",
                 "no @  ", "@ (a)"):
        assert oa._conditional_clauses(text) is None, text
    assert oa._conditional_clauses("no") == [("no", "")]


def test_values_that_keep_the_native_permission():
    """PROVED-EXHAUSTIVE over the purpose and category vocabularies: each single value keeps the native state
    with its rule; ``no`` and the allowing values never do; a mix of a purpose and something else is not kept."""
    for value in oa._PURPOSE_VALUES:
        assert oa._kept_native_rule(value) == ("purpose_value", "purpose_restriction_kept_native")
    for value in oa._CATEGORY_VALUES - oa._PURPOSE_VALUES:
        assert oa._kept_native_rule(value) == ("category_value", "category_value_kept_native")
    for value in ("dismount", "use_sidepath"):
        assert oa._kept_native_rule(value) == (value + "_value", value + "_kept_native")
    for value in ("no", *oa._ALLOW, "unknown", "private;no", "customers;yes", "", "variable"):
        assert oa._kept_native_rule(value) is None, value
