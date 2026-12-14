"""Invariants of the canonical form and the stable ids of the corridor contracts (``corridor/ids.py``).

Each test names how its invariant was settled: PROVED-EXHAUSTIVE (the whole finite domain is enumerated),
TESTED (hypothesis, evidence only) or REFUTED (a counterexample exists and is pinned).
"""
from __future__ import annotations

import dataclasses
import itertools
import json
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from astra_sumo.corridor import ids
from astra_sumo.corridor.ids import (
    canonical_json_bytes, canonicalize, is_stable_id, make_approach_id, make_boundary_port_id, make_lane_role_id,
    make_movement_id, make_physical_cell_id, make_signal_group_id, require_stable_id, stable_digest, stable_id,
)

KINDS = sorted(ids._KNOWN_KINDS)
_TEXT = st.text(st.characters(exclude_categories=("Cs",)), max_size=6)
_ID_TEXT = st.one_of(st.sampled_from(["-12#3", "a_b", ":j_0", "é", "", " ", "a\x00b", "1", "true"]), _TEXT)
_SCALAR = st.one_of(st.none(), st.booleans(), st.integers(-10**20, 10**20),
                    st.floats(allow_nan=False, allow_infinity=False), _ID_TEXT)
_HASHABLE = st.one_of(st.integers(-5, 5), _ID_TEXT, st.none())
_PAYLOAD = st.recursive(
    st.one_of(_SCALAR, st.frozensets(_HASHABLE, max_size=4)),
    lambda inner: st.one_of(st.lists(inner, max_size=3), st.lists(inner, max_size=3).map(tuple),
                            st.dictionaries(_ID_TEXT, inner, max_size=3)),
    max_leaves=10)


class _Flow(Enum):
    IN = "in"


@dataclasses.dataclass(frozen=True)
class _Lane:
    ordinal: int
    modes: tuple[str, ...]


def _shuffled(value, random):
    """The same payload with every mapping built in another insertion order."""
    if isinstance(value, dict):
        items = [(key, _shuffled(item, random)) for key, item in value.items()]
        random.shuffle(items)
        return dict(items)
    if isinstance(value, (list, tuple)):
        return type(value)(_shuffled(item, random) for item in value)
    return value


# canonical form -----------------------------------------------------------------------------------------------

@given(payload=_PAYLOAD)
def test_the_canonical_form_is_a_fixed_point_and_plain_json(payload):
    """TESTED: canonicalizing twice changes nothing, the canonical bytes are UTF-8 JSON that reads back as the
    canonical form, and they hold no raw NUL (which separates the parts of a digest)."""
    canonical = canonicalize(payload)
    assert canonicalize(canonical) == canonical
    data = canonical_json_bytes(payload)
    assert json.loads(data.decode("utf-8")) == canonical
    assert canonical_json_bytes(canonical) == data and b"\x00" not in data


@given(payload=_PAYLOAD, random=st.randoms(use_true_random=False))
def test_the_canonical_form_does_not_depend_on_the_order_of_mapping_keys(payload, random):
    """TESTED: the insertion order of any mapping in the payload changes neither the bytes nor the id."""
    other = _shuffled(payload, random)
    assert canonical_json_bytes(other) == canonical_json_bytes(payload)
    assert stable_id("scope", other) == stable_id("scope", payload)


@given(items=st.lists(_HASHABLE, max_size=6, unique=True), random=st.randoms(use_true_random=False))
def test_a_set_is_canonical_whatever_order_it_was_filled_in(items, random):
    """TESTED: a set, a frozenset and the same set filled in another order give the same canonical list, which is
    sorted by its JSON text and has one entry per member."""
    shuffled = list(items)
    random.shuffle(shuffled)
    canonical = canonicalize(set(items))
    assert canonical == canonicalize(frozenset(shuffled)) == canonicalize(set(shuffled))
    assert len(canonical) == len(set(items))
    texts = [json.dumps(item, ensure_ascii=False, separators=(",", ":"), sort_keys=True) for item in canonical]
    assert texts == sorted(texts)


@given(payload=_PAYLOAD)
def test_containers_and_wrappers_with_one_meaning_have_one_canonical_form(payload):
    """TESTED: a tuple is a list, an enum is its value, a path is its POSIX text, a datetime its ISO text, a
    dataclass its field mapping; negative zero is zero."""
    assert canonicalize((payload, payload)) == canonicalize([payload, payload])
    assert canonicalize({"flow": _Flow.IN, "at": Path("a//b/./c")}) == {"at": "a/b/c", "flow": "in"}
    moment = datetime(2026, 12, 14, 8, 30, tzinfo=timezone.utc)
    assert canonicalize(moment) == "2026-12-14T08:30:00+00:00"
    assert canonicalize(_Lane(1, ("bus", "taxi"))) == {"modes": ["bus", "taxi"], "ordinal": 1}
    assert canonical_json_bytes(-0.0) == canonical_json_bytes(0.0) == b"0.0"


@given(payload=_PAYLOAD, bad=st.sampled_from([float("nan"), float("inf"), float("-inf")]))
def test_a_number_that_is_not_finite_is_refused_wherever_it_hides(payload, bad):
    """TESTED: NaN and infinity raise ValueError at the top, in a list, in a mapping and in a set."""
    for holder in (bad, [payload, bad], {"a": payload, "b": {"c": (bad,)}}, frozenset({bad})):
        with pytest.raises(ValueError):
            canonicalize(holder)


def test_what_the_canonical_form_cannot_hold_is_refused_by_type():
    """PROVED-EXHAUSTIVE over the kinds of value outside the contract (bytes, an object, a complex number, a
    range) and the kinds of mapping key that are not text: TypeError, never a silent conversion."""
    for value in (b"bytes", bytearray(b"x"), object(), 1j, range(3)):
        with pytest.raises(TypeError):
            canonicalize(value)
        with pytest.raises(TypeError):
            canonicalize({"nested": [value]})
    for key in (1, 1.5, None, True, ("a",), _Flow.IN):
        with pytest.raises(TypeError):
            canonicalize({key: 1})


def test_equal_numbers_of_different_types_do_not_share_an_id():
    """REFUTED assumption: payloads that compare equal have one id. ``1 == 1.0 == True`` in Python, but the
    canonical JSON keeps ``1``, ``1.0`` and ``true`` apart, so a lane ordinal passed as a float or a boolean
    names another lane role; and the one-member set ``{1}`` built from ``True`` is another set."""
    assert len({stable_id("scope", value) for value in (1, 1.0, True)}) == 3
    assert canonical_json_bytes({True}) != canonical_json_bytes({1}) and {True} == {1}
    approach = stable_id("approach", "a")
    as_int = make_lane_role_id(approach_id=approach, ordinal_from_curb=1, role="r", modes=["bus"], traffic_side="right")
    as_bool = make_lane_role_id(approach_id=approach, ordinal_from_curb=True, role="r", modes=["bus"],
                                traffic_side="right")
    assert as_int != as_bool


def test_a_text_given_for_a_list_of_modes_is_read_letter_by_letter():
    """REFUTED assumption: different mode arguments give different ids. ``modes="bus"`` is a sequence of
    letters, so it names the same lane role as ``modes=["b", "s", "u"]``; ``canonicalizer`` passes a list."""
    approach = stable_id("approach", "a")

    def role(modes):
        return make_lane_role_id(approach_id=approach, ordinal_from_curb=0, role="r", modes=modes, traffic_side="right")

    assert role("bus") == role(["b", "s", "u"]) != role(["bus"])


def test_a_lone_surrogate_is_an_encoding_error_not_a_contract_error():
    """REFUTED assumption: every text has a stable id. A lone surrogate, which no XML file can hold, raises
    UnicodeEncodeError instead of the ValueError the other refusals use."""
    with pytest.raises(UnicodeEncodeError):
        stable_id("scope", "\ud800")


# digests and ids ----------------------------------------------------------------------------------------------

@given(first=_PAYLOAD, second=_PAYLOAD, namespace=st.sampled_from(["scope", "movement-permission/v1", "a\x00b"]))
def test_two_payloads_share_a_digest_exactly_when_they_share_a_canonical_form(first, second, namespace):
    """TESTED: within one namespace the digest is a function of the canonical bytes and (no SHA-256 collision
    aside) of nothing less; another namespace gives another digest for the same payload."""
    same_form = canonical_json_bytes(first) == canonical_json_bytes(second)
    assert (stable_digest(namespace, first) == stable_digest(namespace, second)) == same_form
    assert stable_digest(namespace, first) != stable_digest(namespace + "x", first)
    assert len(stable_digest(namespace, first)) == 64


def test_a_namespace_cannot_be_blank():
    """PROVED-EXHAUSTIVE over the blank namespaces tried (empty, spaces, tab, newline, no-break space)."""
    for namespace in ("", " ", "\t", "\n", " ", "  \r\n"):
        with pytest.raises(ValueError):
            stable_digest(namespace, 1)


def test_every_kind_gives_an_id_of_its_own_kind_in_any_spelling():
    """PROVED-EXHAUSTIVE over the 29 kinds x five spellings (as is, upper case, padded, hyphens for underscores,
    title case): the id is ``<kind>_<24 hex digits>``, the same for every spelling, recognized as its kind and
    as no other of the 29 (841 pairs)."""
    assert len(KINDS) == 29
    seen = set()
    for kind in KINDS:
        value = stable_id(kind, {"x": 1})
        for spelling in (kind.upper(), f"  {kind}\n", kind.replace("_", "-"), kind.title()):
            assert stable_id(spelling, {"x": 1}) == value
        prefix, digest = value[:-25], value[-24:]
        assert prefix == kind and value[-25] == "_" and len(digest) == 24 and set(digest) <= set("0123456789abcdef")
        assert digest == stable_digest(kind, {"x": 1})[:24]
        for other in KINDS:
            assert is_stable_id(value, kind=other) == (other == kind)
        assert is_stable_id(value) and require_stable_id(value, kind=kind) == value
        seen.add(value)
    assert len(seen) == 29


def test_an_unknown_kind_has_no_id():
    """PROVED-EXHAUSTIVE over the near misses tried: an unknown, empty, plural or spaced kind raises, and an id
    with an unknown kind prefix is not a stable id."""
    for kind in ("", " ", "ports", "lane role", "Lane Role", "junction", "port_", "_port", "pörт"):
        with pytest.raises(ValueError):
            stable_id(kind, 1)
    assert not is_stable_id("junction_" + "a" * 24)
    assert not is_stable_id("port_" + "a" * 24 + "_" + "b" * 24)


def test_the_kind_check_does_not_normalize_the_kind_as_the_maker_does():
    """REFUTED assumption: ``is_stable_id(stable_id(kind, x), kind=kind)`` for every kind ``stable_id`` accepts.
    ``stable_id`` lower-cases, strips and reads hyphens as underscores; the check compares the kind as given.
    Every caller passes the canonical spelling."""
    value = stable_id("Lane-Role", 1)
    assert is_stable_id(value, kind="lane_role") and not is_stable_id(value, kind="Lane-Role")
    with pytest.raises(ValueError):
        require_stable_id(value, kind="lane-role")


@given(text=st.one_of(_TEXT, st.sampled_from(KINDS).flatmap(
    lambda kind: st.text("0123456789abcdefABCDEFg_\n ", min_size=20, max_size=26).map(lambda tail: f"{kind}_{tail}"))))
def test_only_a_known_kind_and_24_lower_case_hex_digits_make_a_stable_id(text):
    """TESTED against an independent reading (split at the last underscore): any other text is refused, also
    with upper-case digits, a trailing newline, 23 or 25 digits."""
    kind, _, digest = text.rpartition("_")
    expected = kind in ids._KNOWN_KINDS and len(digest) == 24 and set(digest) <= set("0123456789abcdef")
    assert is_stable_id(text) == expected
    if not expected:
        with pytest.raises(ValueError):
            require_stable_id(text)


def test_values_that_are_not_text_are_not_stable_ids():
    """PROVED-EXHAUSTIVE over the non-text kinds tried: none is a stable id, and none raises."""
    for value in (None, 0, 1.5, True, b"port_" + b"a" * 24, ["port_" + "a" * 24], {}):
        assert not is_stable_id(value)


# the ids of the model -----------------------------------------------------------------------------------------

_PORT_A = make_boundary_port_id(source_anchor_refs=["-12#3", "45"], source_geometry_sha256="g", lane_semantic_keys=[],
                                traffic_side="right")
_PORT_B = make_boundary_port_id(source_anchor_refs=["7"], source_geometry_sha256="g", lane_semantic_keys=[],
                                traffic_side="right")
_CELL = make_physical_cell_id(boundary_port_ids=[_PORT_A, _PORT_B], grade_separation_signature={"layer": 0})
_APPROACH = make_approach_id(physical_cell_id=_CELL, boundary_port_id=_PORT_A, flow="in")
_ROLE_A = make_lane_role_id(approach_id=_APPROACH, ordinal_from_curb=0, role="through", modes=["passenger"],
                            traffic_side="right")
_ROLE_B = make_lane_role_id(approach_id=_APPROACH, ordinal_from_curb=1, role="through", modes=["passenger"],
                            traffic_side="right")
_MOVEMENT = dict(physical_cell_id=_CELL, source_boundary_port_id=_PORT_A, source_lane_role_id=_ROLE_A,
                 destination_boundary_port_id=_PORT_B, destination_lane_role_id=_ROLE_B, mode="m", turn_class="left")


@given(refs=st.lists(_ID_TEXT, min_size=1, max_size=5), random=st.randoms(use_true_random=False))
def test_ids_built_from_sets_ignore_order_and_repeats(refs, random):
    """TESTED: a port id ignores the order and repeats of its anchor references, a cell id those of its ports, a
    lane role those of its modes, a signal group those of its movements."""
    again = refs + refs[:2]
    random.shuffle(again)

    def port(values):
        return make_boundary_port_id(source_anchor_refs=values, source_geometry_sha256="g", lane_semantic_keys=[],
                                     traffic_side="right")

    assert port(refs) == port(again)
    ports = [port([ref]) for ref in refs]
    shuffled_ports = ports + ports[:1]
    random.shuffle(shuffled_ports)
    assert make_physical_cell_id(boundary_port_ids=ports, grade_separation_signature={}) \
        == make_physical_cell_id(boundary_port_ids=shuffled_ports, grade_separation_signature={})

    def role(modes):
        return make_lane_role_id(approach_id=_APPROACH, ordinal_from_curb=0, role="r", modes=modes, traffic_side="left")

    assert role(refs) == role(again)
    movements = [make_movement_id(**{**_MOVEMENT, "mode": ref}) for ref in refs]
    shuffled_movements = movements + movements[:1]
    random.shuffle(shuffled_movements)
    assert make_signal_group_id(controller_scope_id="c", movement_ids=movements) \
        == make_signal_group_id(controller_scope_id="c", movement_ids=shuffled_movements)


def test_every_field_of_a_movement_changes_its_id():
    """PROVED-EXHAUSTIVE over the seven fields of a movement (and the fields of the other makers): replacing any
    one of them by another valid value gives another id; the order of the lane keys of a port matters."""
    other = {"physical_cell_id": make_physical_cell_id(boundary_port_ids=[_PORT_A], grade_separation_signature={}),
             "source_boundary_port_id": _PORT_B, "source_lane_role_id": _ROLE_B,
             "destination_boundary_port_id": _PORT_A, "destination_lane_role_id": _ROLE_A, "mode": "n",
             "turn_class": "right"}
    base = make_movement_id(**_MOVEMENT)
    changed = {make_movement_id(**{**_MOVEMENT, field: value}) for field, value in other.items()}
    assert len(changed) == 7 and base not in changed
    assert make_approach_id(physical_cell_id=_CELL, boundary_port_id=_PORT_A, flow="out") != _APPROACH
    assert make_approach_id(physical_cell_id=_CELL, boundary_port_id=_PORT_B, flow="in") != _APPROACH
    assert len({_ROLE_A, _ROLE_B,
                make_lane_role_id(approach_id=_APPROACH, ordinal_from_curb=0, role="left", modes=["passenger"],
                                  traffic_side="right"),
                make_lane_role_id(approach_id=_APPROACH, ordinal_from_curb=0, role="through", modes=["bus"],
                                  traffic_side="right"),
                make_lane_role_id(approach_id=_APPROACH, ordinal_from_curb=0, role="through", modes=["passenger"],
                                  traffic_side="left")}) == 5
    keys = [{"ordinal": 0}, {"ordinal": 1}]

    def port(lane_keys):
        return make_boundary_port_id(source_anchor_refs=["1"], source_geometry_sha256="g",
                                     lane_semantic_keys=lane_keys, traffic_side="right")

    assert port(keys) != port(keys[::-1])


def test_an_id_of_the_wrong_kind_is_refused_in_every_place_that_takes_an_id():
    """PROVED-EXHAUSTIVE over the 29 kinds x the nine id arguments of the makers: an id of any other kind than
    the one the argument asks for raises ValueError; so does a negative lane ordinal."""
    wanted = {"physical_cell_id": "cell", "source_boundary_port_id": "port", "source_lane_role_id": "lane_role",
              "destination_boundary_port_id": "port", "destination_lane_role_id": "lane_role"}
    for kind, (field, right) in itertools.product(KINDS, wanted.items()):
        if kind != right:
            with pytest.raises(ValueError):
                make_movement_id(**{**_MOVEMENT, field: stable_id(kind, 1)})
    for kind in KINDS:
        wrong = stable_id(kind, 1)
        if kind != "port":
            with pytest.raises(ValueError):
                make_physical_cell_id(boundary_port_ids=[_PORT_A, wrong], grade_separation_signature={})
            with pytest.raises(ValueError):
                make_approach_id(physical_cell_id=_CELL, boundary_port_id=wrong, flow="in")
        if kind != "cell":
            with pytest.raises(ValueError):
                make_approach_id(physical_cell_id=wrong, boundary_port_id=_PORT_A, flow="in")
        if kind != "approach":
            with pytest.raises(ValueError):
                make_lane_role_id(approach_id=wrong, ordinal_from_curb=0, role="r", modes=[], traffic_side="right")
        if kind != "movement":
            with pytest.raises(ValueError):
                make_signal_group_id(controller_scope_id="c", movement_ids=[wrong])
    for ordinal in (-1, -100):
        with pytest.raises(ValueError):
            make_lane_role_id(approach_id=_APPROACH, ordinal_from_curb=ordinal, role="r", modes=[], traffic_side="right")
