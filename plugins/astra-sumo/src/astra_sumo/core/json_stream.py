"""Write JSON text in large pieces, with the characters of ``json.dumps``.

``json.dump`` and an indented ``json.dumps`` run the pure-Python encoder of the standard library: every token
passes through one generator per nesting level and reaches the file as its own ``write``. A build report holds
tens of millions of tokens, so most of the time of writing it went there. ``write_json`` makes the same decisions
in the same order as that encoder (``json.encoder._make_iterencode`` with its default options: circular references
checked, keys not skipped, NaN allowed), collects the tokens in a list and hands them on about a megabyte at a
time. The document never exists as one string.

It reads a container as the standard encoder does: truth value, ``items()`` of a ``dict``, iteration of a
``list`` or ``tuple``. A ``dict`` or ``list`` subclass that converts its values while it is read is therefore
encoded as before.
"""

from __future__ import annotations

from collections.abc import Callable
from json import JSONEncoder
from json.encoder import INFINITY, encode_basestring, encode_basestring_ascii
from typing import Any

# Tokens collected before they are joined and written: about a megabyte of text for a typical report.
_FLUSH_TOKENS = 1 << 16

_unsupported = JSONEncoder().default  # raises the TypeError of the standard encoder for a value it cannot write


def _float_text(value: float, _repr: Callable[[float], str] = float.__repr__) -> str:
    if value != value:
        return "NaN"
    if value == INFINITY:
        return "Infinity"
    if value == -INFINITY:
        return "-Infinity"
    return _repr(value)


def write_json(
    write: Callable[[str], Any],
    value: Any,
    *,
    indent: int | str | None = None,
    ensure_ascii: bool = True,
    sort_keys: bool = False,
) -> None:
    """Pass the text of ``json.dumps(value, indent=..., ensure_ascii=..., sort_keys=...)`` to ``write`` in pieces.

    A value the standard encoder refuses raises the same error; pieces written before it are not taken back.
    """
    encode_text = encode_basestring_ascii if ensure_ascii else encode_basestring
    if indent is not None and not isinstance(indent, str):
        indent = " " * indent
    item_separator = "," if indent is not None else ", "
    key_separator = ": "
    int_text = int.__repr__
    float_text = _float_text
    markers: dict[int, Any] = {}
    tokens: list[str] = []
    add = tokens.append
    extend = tokens.extend
    limit = _FLUSH_TOKENS
    indent_cache: list[str] = ["\n"] if indent is not None else []
    sep_cache: list[str] = [item_separator + "\n"] if indent is not None else []
    close_list_cache: list[str] = ["\n]"] if indent is not None else []
    close_dict_cache: list[str] = ["\n}"] if indent is not None else []

    def _indent_parts(level: int) -> tuple[str, str]:
        while len(indent_cache) <= level:
            nl = "\n" + indent * len(indent_cache)
            indent_cache.append(nl)
            sep_cache.append(item_separator + nl)
            close_list_cache.append(nl + "]")
            close_dict_cache.append(nl + "}")
        return indent_cache[level], sep_cache[level]

    def flush() -> None:
        write("".join(tokens))
        del tokens[:]

    def write_list(items: Any, level: int) -> None:
        if not items:
            add("[]")
            return
        marker = id(items)
        if marker in markers:
            raise ValueError("Circular reference detected")
        markers[marker] = items
        if indent is not None:
            next_level = level + 1
            newline_indent, separator = _indent_parts(next_level)
            lead = "[" + newline_indent
        else:
            next_level = level
            newline_indent = None
            separator = item_separator
            lead = "["
        for item in items:
            t = type(item)
            if t is str:
                extend((lead, encode_text(item)))
            elif item is None:
                extend((lead, "null"))
            elif t is bool:
                extend((lead, "true" if item else "false"))
            elif t is int:
                extend((lead, int_text(item)))
            elif t is float:
                extend((lead, float_text(item)))
            elif t is dict:
                add(lead)
                write_dict(item, next_level)
            elif t is list or t is tuple:
                add(lead)
                write_list(item, next_level)
            elif isinstance(item, str):
                extend((lead, encode_text(item)))
            elif isinstance(item, int):
                extend((lead, int_text(item)))
            elif isinstance(item, float):
                extend((lead, float_text(item)))
            else:
                add(lead)
                if isinstance(item, (list, tuple)):
                    write_list(item, next_level)
                elif isinstance(item, dict):
                    write_dict(item, next_level)
                else:
                    write_other(item, next_level)
            lead = separator
            if len(tokens) > limit:
                flush()
        if newline_indent is not None:
            add(close_list_cache[level])
        else:
            add("]")
        del markers[marker]

    def write_dict(mapping: Any, level: int) -> None:
        if not mapping:
            add("{}")
            return
        marker = id(mapping)
        if marker in markers:
            raise ValueError("Circular reference detected")
        markers[marker] = mapping
        if indent is not None:
            next_level = level + 1
            newline_indent, separator = _indent_parts(next_level)
            lead = "{" + newline_indent
        else:
            next_level = level
            newline_indent = None
            separator = item_separator
            lead = "{"
        prefix = lead
        first = True
        for key, item in (sorted(mapping.items()) if sort_keys else mapping.items()):
            kt = type(key)
            if kt is str:
                pass
            elif kt is float:
                key = float_text(key)
            elif kt is bool:
                key = "true" if key else "false"
            elif key is None:
                key = "null"
            elif kt is int:
                key = int_text(key)
            elif isinstance(key, str):
                pass
            elif isinstance(key, float):
                key = float_text(key)
            elif isinstance(key, int):
                key = int_text(key)
            else:
                raise TypeError(f"keys must be str, int, float, bool or None, not {key.__class__.__name__}")
            enc_key = encode_text(key)
            vt = type(item)
            if vt is str:
                extend((prefix, enc_key, key_separator, encode_text(item)))
            elif item is None:
                extend((prefix, enc_key, ": null"))
            elif vt is bool:
                extend((prefix, enc_key, ": true" if item else ": false"))
            elif vt is int:
                extend((prefix, enc_key, key_separator, int_text(item)))
            elif vt is float:
                extend((prefix, enc_key, key_separator, float_text(item)))
            elif vt is dict:
                extend((prefix, enc_key, key_separator))
                write_dict(item, next_level)
            elif vt is list or vt is tuple:
                extend((prefix, enc_key, key_separator))
                write_list(item, next_level)
            elif isinstance(item, str):
                extend((prefix, enc_key, key_separator, encode_text(item)))
            elif isinstance(item, int):
                extend((prefix, enc_key, key_separator, int_text(item)))
            elif isinstance(item, float):
                extend((prefix, enc_key, key_separator, float_text(item)))
            else:
                extend((prefix, enc_key, key_separator))
                if isinstance(item, (list, tuple)):
                    write_list(item, next_level)
                elif isinstance(item, dict):
                    write_dict(item, next_level)
                else:
                    write_other(item, next_level)
            if first:
                first = False
                prefix = separator
            if len(tokens) > limit:
                flush()
        if first:
            add(lead)  # a mapping that is true but has no item: the standard encoder still opens it
        if newline_indent is not None:
            add(close_dict_cache[level])
        else:
            add("}")
        del markers[marker]

    def write_other(item: Any, level: int) -> None:
        marker = id(item)
        if marker in markers:
            raise ValueError("Circular reference detected")
        markers[marker] = item
        write_value(_unsupported(item), level)
        del markers[marker]

    def write_value(item: Any, level: int) -> None:
        if isinstance(item, str):
            add(encode_text(item))
        elif item is None:
            add("null")
        elif item is True:
            add("true")
        elif item is False:
            add("false")
        elif isinstance(item, int):
            add(int_text(item))
        elif isinstance(item, float):
            add(float_text(item))
        elif isinstance(item, (list, tuple)):
            write_list(item, level)
        elif isinstance(item, dict):
            write_dict(item, level)
        else:
            write_other(item, level)

    write_value(value, 0)
    if tokens:
        flush()
