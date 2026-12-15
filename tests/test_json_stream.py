import io
import json
import math

import pytest
from hypothesis import given, strategies as st

from astra_sumo.core import json_stream
from astra_sumo.core.json_stream import write_json


def _written(value, **options) -> str:
    out = io.StringIO()
    write_json(out.write, value, **options)
    return out.getvalue()


def _standard(value, **options) -> str:
    """The text of the standard pure-Python encoder, the one ``json.dump`` runs."""
    out = io.StringIO()
    json.dump(value, out, **options)
    return out.getvalue()


_keys = st.one_of(st.text(max_size=6), st.integers(-5, 5), st.booleans(), st.none(),
                  st.floats(allow_nan=False, width=32))
_scalars = st.one_of(st.none(), st.booleans(), st.integers(), st.floats(), st.text(max_size=12))
_values = st.recursive(
    _scalars,
    lambda children: st.one_of(st.lists(children, max_size=5), st.tuples(children, children),
                               st.dictionaries(_keys, children, max_size=5)),
    max_leaves=40,
)
_options = st.fixed_dictionaries({
    "indent": st.sampled_from([None, 0, 2, "\t"]),
    "ensure_ascii": st.booleans(),
    "sort_keys": st.booleans(),
})


@given(value=_values, options=_options)
def test_the_text_is_that_of_the_standard_encoder(value, options) -> None:
    try:
        expected = _standard(value, **options)
    except TypeError as error:  # keys of mixed types cannot be sorted
        with pytest.raises(TypeError) as raised:
            _written(value, **options)
        assert str(raised.value) == str(error)
        return
    assert _written(value, **options) == expected
    if options["indent"] is not None:
        assert expected == json.dumps(value, **options)


@given(value=_values)
def test_the_text_does_not_depend_on_where_the_pieces_end(value) -> None:
    pieces: list[str] = []
    original = json_stream._FLUSH_TOKENS
    json_stream._FLUSH_TOKENS = 3
    try:
        write_json(pieces.append, value, indent=2, sort_keys=False)
    finally:
        json_stream._FLUSH_TOKENS = original
    assert "".join(pieces) == json.dumps(value, indent=2)


def test_special_floats_subclasses_and_key_types_are_written_as_the_standard_encoder_writes_them() -> None:
    class Level(int):
        def __repr__(self) -> str:
            return "Level"

    class Ratio(float):
        def __repr__(self) -> str:
            return "Ratio"

    class Name(str):
        pass

    value = {1.5: math.inf, True: -math.inf, None: [math.nan, Level(3), Ratio(0.25), Name("ä\n ")],
             Level(7): (1, (2, [])), "empty": {}, Name("k"): ""}
    for options in ({}, {"indent": 2}, {"indent": 2, "ensure_ascii": False}, {"ensure_ascii": False}):
        assert _written(value, **options) == _standard(value, **options)


def test_containers_that_convert_while_they_are_read_are_read_the_same_way() -> None:
    class Doubled(dict):
        def __init__(self, source) -> None:
            super().__init__()
            self._source = source

        def __len__(self) -> int:
            return len(self._source)

        def items(self):
            return ((key, item * 2) for key, item in self._source.items())

    class Squares(list):
        def __init__(self, count) -> None:
            super().__init__()
            self._count = count

        def __len__(self) -> int:
            return self._count

        def __iter__(self):
            return (index * index for index in range(self._count))

    class TrueButEmptyDict(dict):
        def __len__(self) -> int:
            return 1

    class TrueButEmptyList(list):
        def __len__(self) -> int:
            return 1

    value = [Doubled({"b": 1, "a": "x"}), Doubled({}), Squares(4), Squares(0), TrueButEmptyDict(), TrueButEmptyList()]
    for options in ({}, {"indent": 2}, {"sort_keys": True}, {"indent": 1, "sort_keys": True}):
        assert _written(value, **options) == _standard(value, **options)


@pytest.mark.parametrize("value", [{"a": {1, 2}}, [object()], {("tuple", "key"): 1}, b"bytes"])
@pytest.mark.parametrize("indent", [None, 2])
def test_a_value_the_standard_encoder_refuses_raises_its_error(value, indent) -> None:
    with pytest.raises(TypeError) as expected:
        _standard(value, indent=indent)
    with pytest.raises(TypeError) as raised:
        _written(value, indent=indent)
    assert str(raised.value) == str(expected.value)


def test_a_circular_reference_is_refused() -> None:
    loop: list = [1]
    loop.append({"again": loop})
    with pytest.raises(ValueError, match="Circular reference detected"):
        _written(loop, indent=2)
    shared = [1, 2]
    assert _written([shared, shared, {"x": shared}]) == json.dumps([shared, shared, {"x": shared}])
