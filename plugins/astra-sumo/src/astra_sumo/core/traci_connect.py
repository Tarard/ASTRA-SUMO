"""Connect to a SUMO process as soon as it listens on its TraCI port."""

from __future__ import annotations

import time
from typing import Any

# What SUMO gets to open its port: the four tries and the three seconds between them that traci.connect was given
# before. Where a refused connection takes a second or two to come back (Windows), the four tries are the limit.
_PATIENCE_SECONDS = 3.0
_LEAST_TRIES = 4
_PAUSE_SECONDS = 0.02


def connect_when_listening(port: int, process: Any, *, label: str | None = None) -> Any:
    """``traci.connect(port, proc=process, label=label)``, tried every few hundredths of a second.

    ``traci.connect`` sleeps a full second after a refused connection, and the first try is always refused: SUMO
    opens its port some tens of milliseconds after it starts. So every observation of a network waited a second.
    Here each try is a single ``traci.connect`` without retries, repeated until SUMO listens or both
    _PATIENCE_SECONDS have passed and _LEAST_TRIES were made. A SUMO process that has ended raises
    ``TraCIException`` at once, as before; one that never listens raises ``FatalTraCIError`` with the number of
    tries made.
    """
    import traci
    from traci.exceptions import FatalTraCIError

    deadline = time.monotonic() + _PATIENCE_SECONDS
    tries = 0
    while True:
        tries += 1
        try:
            return traci.connect(port, numRetries=0, proc=process, label=label)
        except FatalTraCIError:
            if tries >= _LEAST_TRIES and time.monotonic() >= deadline:
                raise FatalTraCIError(f"Could not connect in {tries} tries") from None
            time.sleep(_PAUSE_SECONDS)
