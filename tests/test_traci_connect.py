import time

import pytest
from sumolib.miscutils import getFreeSocketPort
from traci.exceptions import FatalTraCIError, TraCIException

from astra_sumo.core import traci_connect


class _Process:
    def __init__(self, returncode):
        self.returncode = returncode

    def poll(self):
        return self.returncode


def test_a_port_nobody_opens_is_given_up_after_the_patience_and_the_least_tries(monkeypatch, capsys) -> None:
    monkeypatch.setattr(traci_connect, "_PATIENCE_SECONDS", 0.2)
    started = time.monotonic()

    with pytest.raises(FatalTraCIError, match=r"Could not connect in \d+ tries") as raised:
        traci_connect.connect_when_listening(getFreeSocketPort(), _Process(None))

    assert time.monotonic() - started >= 0.2
    assert int(str(raised.value).split()[4]) >= traci_connect._LEAST_TRIES
    assert capsys.readouterr().out == ""  # nothing of traci's retry notices reaches a captured worker output


def test_a_sumo_process_that_has_ended_is_reported_at_once(monkeypatch) -> None:
    monkeypatch.setattr(traci_connect, "_PATIENCE_SECONDS", 30.0)
    started = time.monotonic()

    with pytest.raises(TraCIException, match="already finished"):
        traci_connect.connect_when_listening(getFreeSocketPort(), _Process(1))

    assert time.monotonic() - started < 5
