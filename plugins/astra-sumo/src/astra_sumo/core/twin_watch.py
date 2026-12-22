"""What a twin says while it runs, on stderr: how far the day is, and at once when the network stands still.

The verdict is the gridlock rule of ``twin_report``, applied to the part of the day that is already written. SUMO writes
its outputs in blocks, so what is read here lags behind the run by about 30 records of ``summary.xml``.
"""
from __future__ import annotations

import collections
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .twin_report import clock, gridlock, summary_steps

SUMMARY_PERIOD_S = 30  # simulated seconds between two records: a quarter of an hour of lag
SAY_EVERY_S = 120.0
# The microscopic model names the lane, the mesoscopic one the edge and its segment.
_TELEPORT = re.compile(r"Teleporting vehicle '[^']*'; waited too long(?: \([^)]*\))?, "
                       r"(?:lane='([^']*)_\d+'|from edge '([^']*)':\d+), time=(\d+)")


def say(text: str) -> None:
    """One line for the person or agent that waits. Never stdout: that is the JSON result."""
    print(f"astra twin: {text}", file=sys.stderr, flush=True)


def teleport_places(log_file: Path, *, begin: float, end: float, most: int = 3) -> list[tuple[str, int]]:
    """The edges where most vehicles were teleported between two times, with their number."""
    if not Path(log_file).is_file():
        return []
    text = Path(log_file).read_text(encoding="utf-8", errors="replace")
    found = collections.Counter(lane or edge for lane, edge, at in _TELEPORT.findall(text) if begin <= int(at) < end)
    return sorted(found.items(), key=lambda row: (-row[1], row[0]))[:most]


def gridlock_text(verdict: dict[str, Any], log_file: Path, *, warmup_s: int = 0) -> str:
    """The verdict in words, with the edges of most teleports around its onset. A teleport marks a vehicle that stood for
    minutes somewhere in a queue; the head of that queue, where the cause is, can lie further downstream."""
    onset = verdict["onset_s"] + warmup_s
    places = teleport_places(log_file, begin=onset - 3600, end=onset + 900)
    return (f"gridlock from {verdict['onset']}: the network stood still or more vehicles waited to enter than drove for "
            "an hour; flows, speeds and queues after that are not those of a city"
            + (". Most teleports around then: " + ", ".join(f"{edge} ({count})" for edge, count in places)
               + "; look for the head of the queue downstream of them" if places else ""))


class RunWatch:
    """Reads the outputs of a running simulation. Called every few seconds; a returned text asks for the run to stop."""

    def __init__(self, run_dir: Path, *, begin: int, end: int, counts_end: int | None = None, stop_at_gridlock: bool = False,
                 say_every_s: float = SAY_EVERY_S, tell: Callable[[str], None] = say, second_zero: int = 0) -> None:
        self.run_dir, self.begin, self.end = Path(run_dir), begin, end
        self.counts_end = end if counts_end is None else counts_end
        self.stop_at_gridlock, self.say_every_s, self.tell = stop_at_gridlock, say_every_s, tell
        self.second_zero = second_zero  # the time of day of second 0 (``twin_report.clock``)
        self.said_at = time.monotonic()
        self.jammed = False

    def __call__(self) -> str:
        try:
            return self._look()
        except Exception:  # noqa: BLE001 - a view of half-written files must never end a run
            return ""

    def _look(self) -> str:
        summary = self.run_dir / "summary.xml"
        steps = summary_steps(summary, unfinished=True)
        if not steps:
            return ""
        now, last = time.monotonic(), steps[-1]
        if now - self.said_at >= self.say_every_s:
            self.said_at = now
            # Calibrators send the vehicles of an interval in a burst at its end, and a quiet network empties in between:
            # numbers of two moments compare only when both are taken at the full quarter hour.
            seen = next((step for step in reversed(steps) if step.time % 900 == 0), last)
            self.tell(f"{clock(last.time, self.second_zero)} of {clock(self.end, self.second_zero)} simulated; "
                      f"at {clock(seen.time, self.second_zero)} {seen.running} vehicles drove, "
                      f"{seen.halting} of them stood, {seen.waiting} waited to enter; {last.teleports} teleports so far")
        if self.jammed:
            return ""
        verdict = gridlock(summary, begin=self.begin, end=self.counts_end, unfinished=True, second_zero=self.second_zero)
        if not verdict.get("gridlock"):
            return ""
        self.jammed = True
        self.tell(gridlock_text(verdict, self.run_dir / "sumo.log")
                  + (". The run stops here" if self.stop_at_gridlock else
                     ". The run goes on; supply.stop_at_gridlock would stop it"))
        return "stopped_at_gridlock" if self.stop_at_gridlock else ""
