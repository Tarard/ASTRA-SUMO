import json
import sys
import time

import pytest
from sumolib.miscutils import getFreeSocketPort
from traci.exceptions import FatalTraCIError, TraCIException

from astra_sumo.core import traci_connect
from astra_sumo.core.simulation_stall import monitor_sumo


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


def test_a_sumo_process_that_opens_its_port_late_is_waited_for(monkeypatch) -> None:
    import traci

    now, pauses = [0.0], []

    def connect(port, numRetries, proc, label):  # noqa: N803 - traci's own name
        if now[0] < 40:
            raise FatalTraCIError("refused")
        return "connected"

    def sleep(seconds):
        pauses.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(traci, "connect", connect)
    monkeypatch.setattr(traci_connect.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(traci_connect.time, "sleep", sleep)

    assert traci_connect.connect_when_listening(1, _Process(None)) == "connected"
    assert 40 <= now[0] < 41 and pauses[0] <= 0.02  # quick at first, so that a normal start loses no time


@pytest.mark.parametrize(("code", "reason"), [("import time; time.sleep(60)", "no_connection_to_sumo"),
                                              ("raise SystemExit(1)", "sumo_ended_at_start")])
def test_the_monitor_says_why_sumo_never_ran(monkeypatch, tmp_path, code, reason) -> None:
    monkeypatch.setattr(traci_connect, "_PATIENCE_SECONDS", 0.5 if "sleep" in code else 30.0)
    monitor = tmp_path / "monitor.json"
    started = time.monotonic()

    with pytest.raises((TraCIException, FatalTraCIError)):
        monitor_sumo({"command": [sys.executable, "-c", code], "end_s": 10, "backend": "traci",
                      "all_stopped_timeout_s": 300, "monitor_file": str(monitor), "monitor_interval_s": None})

    report = json.loads(monitor.read_text(encoding="utf-8"))
    assert (report["status"], report["start_failure"]) == ("failed", reason)
    assert time.monotonic() - started < 25
