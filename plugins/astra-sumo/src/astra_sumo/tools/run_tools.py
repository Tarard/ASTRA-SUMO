from __future__ import annotations

from pathlib import Path

from astra_sumo.core.sumo_commands import run_sumo_config


def sumo_run_config(config_path: str, sumo_binary: str = "sumo", timeout_seconds: float = 120.0) -> dict[str, object]:
    return run_sumo_config(
        config_path=Path(config_path),
        sumo_binary=sumo_binary,
        timeout_seconds=timeout_seconds,
    )
