from __future__ import annotations

import functools
import importlib.util
import math
import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable, Mapping

from pydantic import BaseModel


class CommandResult(BaseModel):
    command: list[str]
    cwd: str | None
    status: str
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, object]:
        return self.model_dump(mode="json")


_SUMO_PROGRAMS = frozenset({
    "sumo", "sumo-gui", "netconvert", "netgenerate", "duarouter", "jtrrouter",
    "marouter", "dfrouter", "od2trips", "polyconvert", "activitygen",
    "emissionsmap", "emissionsdrivingcycle",
})


# Whether a command can be asked to end and close its files. Windows has no signal that SUMO answers.
CAN_ASK_TO_STOP = os.name != "nt"


def _is_sumo_command(command: list[str]) -> bool:
    return Path(command[0]).stem.casefold() in _SUMO_PROGRAMS


@functools.lru_cache(maxsize=None)
def _packaged_program(name: str) -> str | None:
    """Path of a SUMO program shipped in the installed ``eclipse-sumo`` package, or None."""
    spec = importlib.util.find_spec("sumo")
    if spec is None or not spec.origin:
        return None
    folder = Path(spec.origin).parent / "bin"
    for candidate in (folder / name, folder / f"{name}.exe"):
        if candidate.is_file():
            return str(candidate)
    return None


def resolve_sumo_program(program: str) -> str:
    """The program a command runs for ``program``.

    A bare SUMO program name (``netconvert``, ``sumo``, ...) means the one of the locked ``eclipse-sumo`` package
    when that is installed, not whichever version comes first on ``PATH``: a machine with another SUMO installed
    built networks with it otherwise. A path, or a name the package does not ship, is used as given.
    """
    if Path(program).name != program or Path(program).stem.casefold() not in _SUMO_PROGRAMS:
        return program
    return _packaged_program(Path(program).stem.casefold()) or program


def _fatal_output(paths: tuple[Path, Path]) -> bool:
    for path in paths:
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 8192))
            if any(line.strip() in {b"Quitting (on error).", b"Quitting (on error)"} for line in stream.read().splitlines()):
                return True
    return False


def _terminate_process_tree(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3, check=False,
                creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()
    process.wait(timeout=3)


def _ask_to_stop(process: subprocess.Popen, grace_seconds: float) -> None:
    """SIGTERM to the whole group, then wait: SUMO ends its step, closes its outputs and writes its statistics."""
    if not CAN_ASK_TO_STOP:  # the caller ends the process tree
        return
    until = time.monotonic() + grace_seconds
    try:
        os.killpg(process.pid, signal.SIGTERM)
        while time.monotonic() < until:
            process.poll()  # reaps the leader; the group is gone when no member is left
            os.killpg(process.pid, 0)
            time.sleep(.05)
    except (ProcessLookupError, PermissionError):
        pass


def _read_output(path: Path) -> str:
    return path.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def run_command(
    command: list[str],
    *,
    cwd: Path | None = None,
    timeout_seconds: float = 60.0,
    env: Mapping[str, str] | None = None,
    watch: Callable[[], str] | None = None,
    watch_every_seconds: float = 10.0,
    grace_seconds: float = 0.0,
) -> CommandResult:
    """Capture UTF-8 output from a finite foreground command without pipe draining.

    ``watch`` is called every ``watch_every_seconds`` while the command runs; a text it returns ends the command with
    status ``stopped`` and that text as ``error``. ``grace_seconds``: before it is killed, at a stop or at the time limit, the
    command is asked to end and has that long to close its files (not on Windows).
    """
    # shortcut: callers must wait for their children; use job tracking before supporting detached launchers.
    if not command:
        return CommandResult(
            command=[],
            cwd=str(cwd) if cwd else None,
            status="fail",
            returncode=None,
            error="command must contain at least one token",
        )

    if not math.isfinite(timeout_seconds) or timeout_seconds < 0:
        return CommandResult(command=command, cwd=str(cwd) if cwd else None, status="fail", returncode=None,
                             error="timeout_seconds must be finite and nonnegative")
    command = [resolve_sumo_program(str(command[0])), *command[1:]]
    deadline = time.monotonic() + timeout_seconds
    monitor_fatal = _is_sumo_command(command)
    temp_parent = Path(tempfile.gettempdir()).resolve()
    try:
        with tempfile.TemporaryDirectory(prefix="astra-command-", dir=temp_parent, ignore_cleanup_errors=True) as directory:
            folder = Path(directory).resolve()
            assert folder.parent == temp_parent
            paths = folder / "stdout.log", folder / "stderr.log"
            fatal_at = None
            timed_out, stopped = False, ""
            next_watch = time.monotonic() + watch_every_seconds
            with paths[0].open("wb") as stdout, paths[1].open("wb") as stderr:
                process = subprocess.Popen(command, cwd=str(cwd) if cwd else None,
                    env=dict(env) if env is not None else None, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                    start_new_session=os.name != "nt", creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                try:
                    while True:
                        now = time.monotonic()
                        if monitor_fatal and fatal_at is None and _fatal_output(paths):
                            fatal_at = now
                        if process.poll() is not None:
                            break
                        timed_out = now >= deadline
                        if watch is not None and now >= next_watch and not timed_out:
                            stopped = watch()
                            next_watch = time.monotonic() + watch_every_seconds
                        if (timed_out or stopped) and grace_seconds > 0:
                            _ask_to_stop(process, grace_seconds)
                        if timed_out or stopped or (fatal_at is not None and now - fatal_at >= 1):
                            _terminate_process_tree(process)
                            break
                        try:
                            process.wait(timeout=min(.05, max(0, deadline - now)))
                        except subprocess.TimeoutExpired:
                            pass
                finally:
                    if process.poll() is None:
                        _terminate_process_tree(process)
            output, errors = (_read_output(path) for path in paths)
            fatal = fatal_at is not None or (monitor_fatal and _fatal_output(paths))
            return CommandResult(command=command, cwd=str(cwd) if cwd else None,
                status="fail" if fatal else "timeout" if timed_out else "stopped" if stopped else
                       "pass" if process.returncode == 0 else "fail",
                returncode=None if (timed_out or stopped) and not fatal else process.returncode, stdout=output, stderr=errors,
                error="SUMO reported a fatal error." if fatal else
                      f"command timed out after {timeout_seconds} seconds" if timed_out else
                      stopped if stopped else
                      f"command exited with return code {process.returncode}" if process.returncode else "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return CommandResult(
            command=command,
            cwd=str(cwd) if cwd else None,
            status="fail",
            returncode=None,
            error=f"{type(exc).__name__}: {exc}",
        )
