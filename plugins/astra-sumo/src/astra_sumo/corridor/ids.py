from __future__ import annotations

import _json
import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, is_dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel

_HEX_CHARS = frozenset("0123456789abcdef")
_C_JSON_ITER = _json.make_encoder(
    None, None, json.encoder.encode_basestring, None, ":", ",", True, False, False
)


def _json_dump(value: Any) -> str:
    return "".join(_C_JSON_ITER(value, 0))


STABLE_ID_SCHEMA = "torii.corridor.stable-id/v1"
_STABLE_ID_RE = re.compile(r"^(?P<kind>[a-z][a-z0-9_]*)_(?P<digest>[0-9a-f]{24})$")
_KNOWN_KINDS = frozenset(
    {
        "approach",
        "artifact",
        "binding",
        "calibration",
        "candidate",
        "cell",
        "controller",
        "coverage",
        "conflict",
        "delta",
        "evidence",
        "finding",
        "hypothesis",
        "invariant",
        "lane_role",
        "manifest",
        "movement",
        "operation",
        "path",
        "policy",
        "port",
        "program",
        "request",
        "review",
        "signature",
        "scope",
        "signal_group",
        "toolchain",
        "transition",
    }
)


def _canonicalize_impl(value: Any, *, sort_dicts: bool) -> Any:
    t = type(value)
    if t is str or t is int or t is bool or value is None:
        return value
    if t is float:
        if not math.isfinite(value):
            raise ValueError("Stable semantic payloads cannot contain NaN or infinity.")
        return 0.0 if value == 0.0 else value
    if t is dict:
        out: dict[str, Any] = {}
        for key, item in value.items():
            if type(key) is not str and not isinstance(key, str):
                raise TypeError("Canonical mapping keys must be strings.")
            out[key] = _canonicalize_impl(item, sort_dicts=sort_dicts)
        return {key: out[key] for key in sorted(out)} if sort_dicts else out
    if t is list or t is tuple:
        return [_canonicalize_impl(item, sort_dicts=sort_dicts) for item in value]
    if t is set or t is frozenset:
        items = [_canonicalize_impl(item, sort_dicts=sort_dicts) for item in value]
        return sorted(items, key=_canonical_json)
    if isinstance(value, BaseModel):
        return _canonicalize_impl(value.model_dump(mode="json", exclude_none=False), sort_dicts=sort_dicts)
    if is_dataclass(value) and not isinstance(value, type):
        return _canonicalize_impl(asdict(value), sort_dicts=sort_dicts)
    if isinstance(value, Enum):
        return _canonicalize_impl(value.value, sort_dicts=sort_dicts)
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        out = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("Canonical mapping keys must be strings.")
            out[key] = _canonicalize_impl(item, sort_dicts=sort_dicts)
        return {key: out[key] for key in sorted(out)} if sort_dicts else out
    if isinstance(value, (set, frozenset)):
        items = [_canonicalize_impl(item, sort_dicts=sort_dicts) for item in value]
        return sorted(items, key=_canonical_json)
    if isinstance(value, (tuple, list)):
        return [_canonicalize_impl(item, sort_dicts=sort_dicts) for item in value]
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Stable semantic payloads cannot contain NaN or infinity.")
        return 0.0 if value == 0.0 else value
    if isinstance(value, (str, int, bool)):
        return value
    raise TypeError(f"Unsupported stable semantic payload type: {type(value).__name__}")


def canonicalize(value: Any) -> Any:
    """Return a deterministic JSON-compatible semantic representation."""
    return _canonicalize_impl(value, sort_dicts=True)


def _canonical_json(value: Any) -> str:
    return _json_dump(_canonicalize_impl(value, sort_dicts=False))


def _canonical_json_trusted(value: Any) -> str:
    """Fast C-level canonical JSON for internal payloads known to use string dict keys."""
    try:
        text = "".join(_C_JSON_ITER(value, 0))
    except (TypeError, ValueError):
        return _canonical_json(value)
    if "-0.0" in text:
        return _canonical_json(value)
    return text


def canonical_json_bytes(value: Any) -> bytes:
    return _canonical_json(value).encode("utf-8")


_SCHEMA_PREFIX_BYTES = (STABLE_ID_SCHEMA + "\0").encode("utf-8")


def _digest_json(namespace: str, encoded_json: str) -> str:
    if not namespace.strip():
        raise ValueError("Stable digest namespace cannot be empty.")
    digest = hashlib.sha256(_SCHEMA_PREFIX_BYTES)
    digest.update(namespace.encode("utf-8"))
    digest.update(b"\0")
    digest.update(encoded_json.encode("utf-8"))
    return digest.hexdigest()


def stable_digest(namespace: str, payload: Any) -> str:
    return _digest_json(namespace, _canonical_json(payload))


def _stable_digest_fast(namespace: str, payload: Any) -> str:
    return _digest_json(namespace, _canonical_json_trusted(payload))


def stable_id(kind: str, semantic_key: Any) -> str:
    normalized_kind = kind if kind in _KNOWN_KINDS else kind.strip().lower().replace("-", "_")
    if normalized_kind not in _KNOWN_KINDS:
        raise ValueError(f"Unknown stable ID kind: {kind}")
    return f"{normalized_kind}_{stable_digest(normalized_kind, semantic_key)[:24]}"


def _stable_id_fast(kind: str, semantic_key: Any) -> str:
    normalized_kind = kind if kind in _KNOWN_KINDS else kind.strip().lower().replace("-", "_")
    if normalized_kind not in _KNOWN_KINDS:
        raise ValueError(f"Unknown stable ID kind: {kind}")
    return f"{normalized_kind}_{_stable_digest_fast(normalized_kind, semantic_key)[:24]}"


def is_stable_id(value: str, *, kind: str | None = None) -> bool:
    text = value if type(value) is str else str(value)
    sep = text.rfind("_")
    if sep <= 0 or len(text) - sep - 1 != 24:
        return False
    parsed_kind = text[:sep]
    if parsed_kind not in _KNOWN_KINDS:
        return False
    if kind is not None and parsed_kind != kind:
        return False
    digest = text[sep + 1 :]
    return _HEX_CHARS.issuperset(digest)


def require_stable_id(value: str, *, kind: str | None = None) -> str:
    if not is_stable_id(value, kind=kind):
        expected = f" of kind {kind!r}" if kind else ""
        raise ValueError(f"Expected a ASTRA stable ID{expected}: {value!r}")
    return value


def make_boundary_port_id(
    *,
    source_anchor_refs: Sequence[str],
    source_geometry_sha256: str,
    lane_semantic_keys: Sequence[Mapping[str, Any]],
    traffic_side: str,
) -> str:
    return stable_id(
        "port",
        {
            "source_anchor_refs": sorted({str(value) for value in source_anchor_refs}),
            "source_geometry_sha256": source_geometry_sha256,
            "lane_semantic_keys": list(lane_semantic_keys),
            "traffic_side": traffic_side,
        },
    )


def make_physical_cell_id(
    *,
    boundary_port_ids: Sequence[str],
    grade_separation_signature: Mapping[str, Any],
) -> str:
    for port_id in boundary_port_ids:
        require_stable_id(port_id, kind="port")
    return stable_id(
        "cell",
        {
            "boundary_port_ids": sorted(set(boundary_port_ids)),
            "grade_separation": grade_separation_signature,
        },
    )


def make_approach_id(*, physical_cell_id: str, boundary_port_id: str, flow: str) -> str:
    require_stable_id(physical_cell_id, kind="cell")
    require_stable_id(boundary_port_id, kind="port")
    return _stable_id_fast(
        "approach",
        {
            "physical_cell_id": physical_cell_id,
            "boundary_port_id": boundary_port_id,
            "flow": flow,
        },
    )


def make_lane_role_id(
    *,
    approach_id: str,
    ordinal_from_curb: int,
    role: str,
    modes: Sequence[str],
    traffic_side: str,
) -> str:
    require_stable_id(approach_id, kind="approach")
    if ordinal_from_curb < 0:
        raise ValueError("Lane ordinal from curb must be non-negative.")
    return _stable_id_fast(
        "lane_role",
        {
            "approach_id": approach_id,
            "ordinal_from_curb": ordinal_from_curb,
            "role": role,
            "modes": sorted(set(modes)),
            "traffic_side": traffic_side,
        },
    )


def make_movement_id(
    *,
    physical_cell_id: str,
    source_boundary_port_id: str,
    source_lane_role_id: str,
    destination_boundary_port_id: str,
    destination_lane_role_id: str,
    mode: str,
    turn_class: str,
) -> str:
    require_stable_id(physical_cell_id, kind="cell")
    require_stable_id(source_boundary_port_id, kind="port")
    require_stable_id(source_lane_role_id, kind="lane_role")
    require_stable_id(destination_boundary_port_id, kind="port")
    require_stable_id(destination_lane_role_id, kind="lane_role")
    return _stable_id_fast(
        "movement",
        {
            "physical_cell_id": physical_cell_id,
            "source_boundary_port_id": source_boundary_port_id,
            "source_lane_role_id": source_lane_role_id,
            "destination_boundary_port_id": destination_boundary_port_id,
            "destination_lane_role_id": destination_lane_role_id,
            "mode": mode,
            "turn_class": turn_class,
        },
    )


def make_signal_group_id(*, controller_scope_id: str, movement_ids: Sequence[str]) -> str:
    for movement_id in movement_ids:
        require_stable_id(movement_id, kind="movement")
    return _stable_id_fast(
        "signal_group",
        {
            "controller_scope_id": controller_scope_id,
            "movement_ids": sorted(set(movement_ids)),
        },
    )
