"""Start SUMO for a test and talk to it over TraCI."""

from __future__ import annotations

import subprocess
from typing import IO, Any

from sumolib.miscutils import getFreeSocketPort

from astra_sumo.core.traci_connect import connect_when_listening


def start_sumo(command: list[str], *, label: str, stdout: IO[Any] | None = None) -> Any:
    """Start ``command`` with a TraCI port and return the connection, registered under ``label``.

    ``traci.start`` does the same but sleeps a second before its second try to connect, and SUMO never listens
    at the first one. Closing the connection waits for the SUMO process, as with ``traci.start``.
    """
    port = getFreeSocketPort()
    process = subprocess.Popen([*command, "--remote-port", str(port)], stdout=stdout)
    return connect_when_listening(port, process, label=label)
