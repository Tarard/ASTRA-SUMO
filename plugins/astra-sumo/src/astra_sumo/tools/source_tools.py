from __future__ import annotations

from pathlib import Path
from typing import Any

from astra_sumo.sources.zurich import write_zurich_tables


def sumo_source_zurich_tables(
    counts_file: str,
    output_dir: str,
    window_begin: str,
    window_end: str,
    bbox: str | None = None,
) -> dict[str, Any]:
    """Write the detector and count tables of the twin from a Stadt Zürich hourly count file."""
    try:
        return write_zurich_tables(counts_file=Path(counts_file), output_dir=Path(output_dir),
                                   window_begin=window_begin, window_end=window_end, bbox=bbox)
    except (OSError, ValueError, KeyError) as exc:
        return {"status": "blocked", "reason": f"invalid_request: {exc}"}
