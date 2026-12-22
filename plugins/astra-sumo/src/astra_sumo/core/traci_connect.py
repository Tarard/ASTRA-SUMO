"""Connect to a SUMO process as soon as it listens on its TraCI port."""

from __future__ import annotations

import time
from typing import Any

# What a living SUMO process gets to open its port. Three seconds were too few: on a machine with a load of 30 SUMO took
# ten. Where a refused connection takes a second or two to come back (Windows), the least tries can take longer.
_PATIENCE_SECONDS = 60.0
_LEAST_TRIES = 4
# SUMO normally listens after some tens of milliseconds; one that does not within a few seconds is asked less often.
_PAUSE_SECONDS = 0.02
_EAGER_SECONDS = 3.0
_LATER_PAUSE_SECONDS = 0.25


def connect_when_listening(port: int, process: Any, *, label: str | None = None) -> Any:
    """``traci.connect(port, proc=process, label=label)``, tried every few hundredths of a second, later every quarter.

    ``traci.connect`` sleeps a full second after a refused connection, and the first try is always refused: SUMO
    opens its port some tens of milliseconds after it starts. So every observation of a network waited a second.
    Here each try is a single ``traci.connect`` without retries, repeated until SUMO listens or both
    _PATIENCE_SECONDS have passed and _LEAST_TRIES were made. A SUMO process that has ended raises
    ``TraCIException`` at once, as before; one that never listens raises ``FatalTraCIError`` with the number of
    tries made.
    """
    import traci
    from traci.exceptions import FatalTraCIError

    started = time.monotonic()
    tries = 0
    while True:
        tries += 1
        try:
            return traci.connect(port, numRetries=0, proc=process, label=label)
        except FatalTraCIError:
            waited = time.monotonic() - started
            if tries >= _LEAST_TRIES and waited >= _PATIENCE_SECONDS:
                raise FatalTraCIError(f"Could not connect in {tries} tries") from None
            time.sleep(_PAUSE_SECONDS if waited < _EAGER_SECONDS else _LATER_PAUSE_SECONDS)
