"""Properties of the runtime layer: command results, the command runner, SUMO program names, atomic artifact
writes, digests and the environment report.

Each test states the general rule behind one fixed bug; the docstring names the commit or the regression test.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import assume, given, settings, strategies as st

from astra_sumo.core import artifact_io, command_runner, sumo_commands
from astra_sumo.core.candidate_contracts import file_sha256 as contract_file_sha256
from astra_sumo.core.command_results import command_result_dict
from astra_sumo.core.command_runner import CommandResult, run_command
from astra_sumo.core.digests import file_sha256
from astra_sumo.core.environment import collect_environment_report

SUMO_PROGRAMS = sorted(command_runner._SUMO_PROGRAMS)
FATAL = b"Quitting (on error)."
json_scalars = (st.none() | st.booleans() | st.integers(-10**12, 10**12)
                | st.floats(allow_nan=False, allow_infinity=False) | st.text(max_size=12))
json_values = st.recursive(
    json_scalars, lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=6), inner, max_size=4),
    max_leaves=10)
return_codes = st.sampled_from([0, 1, 2, 7, -11, -9, 3221225477, 255]) | st.integers(-2**31, 2**32)
short_text = st.text(max_size=16)
command_results = st.builds(
    CommandResult, command=st.lists(short_text, max_size=3), cwd=st.none() | short_text,
    status=st.sampled_from(["pass", "fail", "timeout"]), returncode=st.none() | return_codes, stdout=short_text,
    stderr=short_text, error=short_text)


def _spelled(name: str, mask: list[bool]) -> str:
    return "".join(char.upper() if up else char for char, up in zip(name, mask + [False] * len(name)))


@given(result=command_results, extra=st.dictionaries(st.text(min_size=1, max_size=5), json_values, max_size=3),
       mode=st.sampled_from(["fail", "raise", "attributes"]))
def test_a_command_result_is_read_the_same_whatever_form_carries_it(result, extra, mode) -> None:
    """deb22933: a ``CommandResult``, its dict and a pydantic copy read to the same new report with every field,
    whatever the ``unknown`` mode; reading is idempotent, never changes its input, and the report builds the
    same result again."""
    as_dict = result.to_dict()
    report = command_result_dict(result, unknown=mode)
    assert report == as_dict and report is not as_dict
    assert CommandResult(**report) == result
    mapping = {**extra, **as_dict}
    before = json.dumps(mapping, sort_keys=True)
    read = command_result_dict(mapping, unknown=mode)
    assert read == mapping and read is not mapping and json.dumps(mapping, sort_keys=True) == before
    assert command_result_dict(read, unknown=mode) == read
    bare = SimpleNamespace(model_dump=lambda mode="json": dict(as_dict))
    assert command_result_dict(bare, unknown=mode) == as_dict


@given(returncode=st.none() | return_codes, has_code=st.booleans(), status=st.none() | st.sampled_from(["pass", "fail", "timeout", "blocked"]),
       extra=st.dictionaries(st.sampled_from(["stdout", "stderr", "error", "command"]), short_text, max_size=3))
def test_a_report_without_a_status_passes_only_on_return_code_zero(returncode, has_code, status, extra) -> None:
    """deb22933 and f7b45f4a: a report that already has a status keeps it; one with only a return code is
    ``pass`` for 0 and ``fail`` for every other code or none; one with neither gets no invented status."""
    mapping = dict(extra)
    if has_code:
        mapping["returncode"] = returncode
    if status is not None:
        mapping["status"] = status
    report = command_result_dict(mapping)
    assert {key: value for key, value in report.items() if key != "status"} == {
        key: value for key, value in mapping.items() if key != "status"}
    if status is not None:
        assert report["status"] == status
    elif has_code:
        assert report["status"] == ("pass" if returncode == 0 else "fail")
    else:
        assert "status" not in report


@given(returncode=st.none() | return_codes, status=st.none() | st.sampled_from(["pass", "fail", "timeout"]),
       stdout=short_text, stderr=short_text, type_name=st.from_regex(r"[A-Z][a-zA-Z]{0,8}", fullmatch=True))
def test_an_object_that_is_no_command_result_never_reads_as_a_pass_by_accident(
        returncode, status, stdout, stderr, type_name) -> None:
    """deb22933: an object of an unknown type is a ``fail`` report naming its type by default, a ``TypeError``
    when asked, and in ``attributes`` mode exactly its status, return code and output; without a status it
    passes only on return code 0."""
    attributes = {"returncode": returncode, "stdout": stdout, "stderr": stderr}
    if status is not None:
        attributes["status"] = status
    thing = type(type_name, (), attributes)()
    failed = command_result_dict(thing)
    assert failed["status"] == "fail" and failed["returncode"] is None and type_name in failed["error"]
    with pytest.raises(TypeError, match=type_name):
        command_result_dict(thing, unknown="raise")
    read = command_result_dict(thing, unknown="attributes")
    assert (read["returncode"], read["stdout"], read["stderr"], read["error"]) == (returncode, stdout, stderr, "")
    assert read["status"] == (status if status is not None else "pass" if returncode == 0 else "fail")


@given(command=st.lists(short_text, max_size=3),
       timeout=st.sampled_from([math.nan, math.inf, -math.inf]) | st.floats(max_value=0, exclude_max=True, allow_nan=False),
       empty=st.booleans())
def test_an_empty_command_or_an_invalid_deadline_starts_no_process(command, timeout, empty) -> None:
    """32118df9: an empty command, or a deadline that is negative, infinite or not a number, is a ``fail``
    result without a return code and no process is started."""
    started: list[object] = []
    command = [] if empty else ["program", *command]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(command_runner.subprocess, "Popen", lambda *args, **kwargs: started.append(args))
        result = run_command(command, timeout_seconds=60.0 if empty else timeout)
    assert started == []
    assert result.status == "fail" and result.returncode is None and result.error
    assert result.command == command and (result.stdout, result.stderr) == ("", "")


output_lines = st.lists(
    st.sampled_from([FATAL, FATAL[:-1], b"  " + FATAL + b"\t", b"'" + FATAL + b"'", b"Error: " + FATAL, b"Quitting.",
                     b"Warning: slow", b"", b"\xff\xfe broken", "Stra\u00dfe".encode()]) | st.binary(max_size=12),
    max_size=6)
line_ends = st.sampled_from([b"\n", b"\r\n", b"\r"])


def _joined(lines: list[bytes], end: bytes, padding: int) -> bytes:
    return b"x" * padding + end.join(lines)


def _has_fatal_line(data: bytes) -> bool:
    return any(line.strip() in {FATAL, FATAL[:-1]} for line in data[-8192:].splitlines())


@settings(max_examples=60)
@given(code=return_codes, program=st.sampled_from(SUMO_PROGRAMS + ["python", "git", "sumo-tool", "netedit"]),
       suffix=st.sampled_from(["", ".exe"]), folder=st.sampled_from(["", "/opt/sumo/bin/"]),
       out_lines=output_lines, err_lines=output_lines, end=line_ends, padding=st.sampled_from([0, 0, 9000]))
def test_a_finished_process_keeps_its_return_code_its_output_and_a_fatal_sumo_line(
        code, program, suffix, folder, out_lines, err_lines, end, padding) -> None:
    """f7b45f4a and 32118df9: whatever a finished process returned, the result keeps that return code and the
    whole captured output (decoded with replacement, newlines normalised), also when the output is empty; it
    passes only on code 0, a non-zero code is named in the error, and a line ``Quitting (on error).`` in the
    last 8192 bytes fails a SUMO program whatever its code but means nothing for another program."""
    stdout, stderr = _joined(out_lines, end, padding), _joined(err_lines, end, 0)
    started: list[list[str]] = []

    def popen(command, **kwargs):
        started.append(command)
        kwargs["stdout"].write(stdout)
        kwargs["stderr"].write(stderr)
        kwargs["stdout"].flush()
        kwargs["stderr"].flush()
        return SimpleNamespace(returncode=code, poll=lambda: code, pid=0)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(command_runner.subprocess, "Popen", popen)
        patch.setattr(command_runner, "_packaged_program", lambda name: None)
        result = run_command([folder + program + suffix, "-n", "x.net.xml"], timeout_seconds=30)
    assert started == [[folder + program + suffix, "-n", "x.net.xml"]]
    assert result.returncode == code
    for data, text in ((stdout, result.stdout), (stderr, result.stderr)):
        assert text == io.TextIOWrapper(io.BytesIO(data), encoding="utf-8", errors="replace", newline=None).read()
    fatal = program in SUMO_PROGRAMS and (_has_fatal_line(stdout) or _has_fatal_line(stderr))
    assert result.status == ("pass" if code == 0 and not fatal else "fail")
    if fatal:
        assert result.error == "SUMO reported a fatal error."
    else:
        assert (str(code) in result.error) if code else result.error == ""


@settings(max_examples=5)
@given(timeout=st.floats(0, 0.3), text=st.sampled_from(["partial", "Stra\u00dfe", ""]))
def test_a_command_that_outlives_its_deadline_is_stopped_soon_after_it(timeout, text) -> None:
    """32118df9 and 18b400b1: a command still running at its deadline is killed and reported as ``timeout``
    without a return code within a bounded time, and what it had printed is kept."""
    script = f"import sys,time;sys.stdout.buffer.write({text.encode()!r});sys.stdout.flush();time.sleep(60)"
    started = time.monotonic()
    result = run_command([sys.executable, "-c", script], timeout_seconds=timeout)
    assert time.monotonic() - started < timeout + 20
    assert result.status == "timeout" and result.returncode is None and "timed out" in result.error
    assert result.stdout in {"", text}


@given(name=st.sampled_from(SUMO_PROGRAMS), mask=st.lists(st.booleans(), max_size=8), suffix=st.sampled_from(["", ".exe", ".EXE"]),
       shipped=st.sets(st.sampled_from(SUMO_PROGRAMS)), folder=st.sampled_from(["/usr/bin/", "bin/", "./", "..\\", "C:\\sumo\\bin\\"]),
       other=st.text(max_size=12))
def test_only_a_bare_sumo_program_name_becomes_the_packaged_program(name, mask, suffix, shipped, folder, other) -> None:
    """d2f27e34 and dfa8d556: a bare SUMO program name, in any case and with or without ``.exe``, runs the
    program of the locked package when the package ships it; a path, a program the package does not ship and
    any other name are used exactly as given; resolving twice changes nothing."""
    spelled = _spelled(name, mask) + suffix
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(command_runner, "_packaged_program", lambda wanted: f"/package/bin/{wanted}" if wanted in shipped else None)
        resolved = command_runner.resolve_sumo_program(spelled)
        assert resolved == (f"/package/bin/{name}" if name in shipped else spelled)
        assert command_runner.resolve_sumo_program(resolved) == resolved
        if sys.platform != "win32" and "\\" in folder:
            folder = "/opt/"
        assert command_runner.resolve_sumo_program(folder + spelled) == folder + spelled
        if Path(other).stem.casefold() not in command_runner._SUMO_PROGRAMS and "\x00" not in other:
            assert command_runner.resolve_sumo_program(other) == other
    assert command_runner._is_sumo_command([folder + spelled]) and command_runner._is_sumo_command([spelled, "-c", "x"])


def _named_program(value: str) -> str:
    """Slow reference: the last path component, lower case, without one ``.exe``."""
    last = re.split(r"[\\/]", value)[-1].casefold()
    return last[:-4] if last.endswith(".exe") else last


program_values = st.one_of(
    st.text(max_size=20),
    st.builds(lambda folder, name, mask, suffix, tail: folder + _spelled(name, mask) + suffix + tail,
              st.sampled_from(["", "/usr/bin/", "..\\..\\", "C:\\x\\", "../", "sumo/"]),
              st.sampled_from(["sumo", "sumo-gui", "netconvert", "python", "bash", "cmd", "sumo-gui2", "duarouter"]),
              st.lists(st.booleans(), max_size=6), st.sampled_from(["", ".exe", ".EXE", ".bat", ".exe.sh"]),
              st.sampled_from(["", "", "", " -c x", ";id", "/", "\\", " ", "\n"])))


@given(value=program_values, argument=st.sampled_from(sorted(sumo_commands._PROGRAMS_BY_ARGUMENT)))
def test_an_executable_argument_may_name_only_its_own_sumo_program(value, argument) -> None:
    """9f791188: a value is accepted, and returned unchanged, exactly when its last path component is the SUMO
    program of that argument (any case, with or without ``.exe``); every other program, a name with anything
    appended and a path that ends elsewhere raise ``ValueError``; ``None`` stays ``None``."""
    programs = sumo_commands._PROGRAMS_BY_ARGUMENT[argument]
    assert sumo_commands.checked_program(None, argument) is None
    if _named_program(value) in programs:
        assert sumo_commands.checked_program(value, argument) is value
        assert command_runner._is_sumo_command([value.replace("\\", "/")])
    else:
        with pytest.raises(ValueError, match=argument):
            sumo_commands.checked_program(value, argument)


@given(sumo=st.none() | program_values, netconvert=st.none() | program_values, positional=st.booleans(),
       first=st.text(max_size=6))
def test_a_wrapped_tool_runs_only_when_every_executable_argument_is_allowed(sumo, netconvert, positional, first) -> None:
    """9f791188: a tool wrapped for MCP is called, with its arguments unchanged, only when each executable
    argument it received names its own program, given by position or by keyword; otherwise it raises before
    the tool runs. A tool without executable arguments is not wrapped at all."""
    calls: list[tuple] = []

    def tool(path, sumo_binary="sumo", netconvert_binary="netconvert", timeout_seconds=1.0):
        calls.append((path, sumo_binary, netconvert_binary))
        return {"status": "pass"}

    def plain(path, binary="anything"):
        return path

    assert sumo_commands.with_checked_programs(plain) is plain
    wrapped = sumo_commands.with_checked_programs(tool)
    keywords = {key: value for key, value in (("sumo_binary", sumo), ("netconvert_binary", netconvert)) if value is not None}
    allowed = all(_named_program(value) in sumo_commands._PROGRAMS_BY_ARGUMENT[key] for key, value in keywords.items())
    arguments = (first, sumo) if positional and sumo is not None else (first,)
    if positional and sumo is not None:
        keywords.pop("sumo_binary")
    if allowed:
        assert wrapped(*arguments, **keywords) == {"status": "pass"}
        assert calls == [(first, sumo if sumo is not None else "sumo", netconvert if netconvert is not None else "netconvert")]
    else:
        with pytest.raises(ValueError, match="must name"):
            wrapped(*arguments, **keywords)
        assert calls == []


@settings(max_examples=25)
@given(in_home=st.dictionaries(st.sampled_from(["sumo", "netconvert", "netgenerate", "duarouter"]), st.sampled_from(["", ".exe"])),
       on_path=st.dictionaries(st.sampled_from(["sumo", "netconvert", "netgenerate", "duarouter"]), st.text(min_size=1, max_size=10)),
       tools=st.booleans(), home_set=st.booleans())
def test_each_program_comes_from_sumo_home_when_it_is_there_and_from_the_path_otherwise(in_home, on_path, tools, home_set) -> None:
    """dfa8d556 (tests/test_sumo_commands.py): a program in ``SUMO_HOME/bin``, named with or without ``.exe``,
    is the one discovered; a program missing there is whatever ``PATH`` gives or ``None``; without ``SUMO_HOME``
    everything comes from ``PATH``; ``randomTrips`` is reported only when the file exists."""
    with tempfile.TemporaryDirectory() as directory, pytest.MonkeyPatch.context() as patch:
        home = Path(directory).resolve()
        (home / "bin").mkdir()
        for name, suffix in in_home.items():
            (home / "bin" / f"{name}{suffix}").write_bytes(b"")
        if tools:
            (home / "tools").mkdir()
            (home / "tools" / "randomTrips.py").write_bytes(b"")
        if home_set:
            patch.setenv("SUMO_HOME", f" {home} ")
        else:
            patch.delenv("SUMO_HOME", raising=False)
        patch.setattr(sumo_commands.shutil, "which", lambda name: on_path.get(name))
        found = sumo_commands.discover_binaries()
        for name in ("sumo", "netconvert", "netgenerate", "duarouter"):
            if home_set and name in in_home:
                assert found[name] == str(home / "bin" / f"{name}{in_home[name]}")
            else:
                assert found[name] == on_path.get(name)
        assert found["randomTrips"] == (str(home / "tools" / "randomTrips.py") if home_set and tools else None)


def _leftovers(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir() if path.name != "out.json")


@settings(max_examples=40)
@given(payload=json_values, indent=st.sampled_from([None, 0, 1, 2, 4]), ensure_ascii=st.booleans(), sort_keys=st.booleans(),
       previous=st.none() | st.binary(max_size=20))
def test_an_atomic_json_write_is_the_bytes_of_json_dumps_and_leaves_nothing_else(
        payload, indent, ensure_ascii, sort_keys, previous) -> None:
    """9b43adfe and 929b7dd5 (tests/test_artifact_io.py): the streamed JSON writer puts exactly the UTF-8 bytes
    of ``json.dumps`` with the same options at the destination, replacing what was there, and leaves no
    temporary file beside it; the file reads back as the payload."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "nested" / "out.json"
        if previous is not None:
            path.parent.mkdir()
            path.write_bytes(previous)
        artifact_io.write_json_atomic(path, payload, indent=indent, ensure_ascii=ensure_ascii, sort_keys=sort_keys)
        expected = json.dumps(payload, indent=indent, ensure_ascii=ensure_ascii, sort_keys=sort_keys)
        assert path.read_bytes() == expected.encode("utf-8")
        assert json.loads(path.read_bytes()) == json.loads(expected)
        assert _leftovers(path.parent) == []
        assert file_sha256(path) == hashlib.sha256(expected.encode("utf-8")).hexdigest()


@settings(max_examples=40)
@given(payload=json_values, key=st.text(max_size=5), depth=st.integers(0, 3), indent=st.sampled_from([None, 2]),
       previous=st.none() | st.binary(max_size=20), writer=st.sampled_from(["json", "text", "stream"]))
def test_a_failed_atomic_write_keeps_the_old_file_and_leaves_no_temporary_file(
        payload, key, depth, indent, previous, writer) -> None:
    """9b43adfe (tests/test_artifact_io.py::test_json_serialization_failure_preserves_existing_destination): a
    JSON payload that cannot be serialised at any depth, a text that cannot be encoded and a streamed write
    that raises all leave the destination exactly as it was (or absent) and no temporary file."""
    bad: object = {1, 2}
    for _ in range(depth):
        bad = [payload, {key: bad}]
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "out.json"
        if previous is not None:
            path.write_bytes(previous)
        if writer == "json":
            with pytest.raises(TypeError):
                artifact_io.write_json_atomic(path, {"first": payload, "bad": bad}, indent=indent)
        elif writer == "text":
            with pytest.raises(UnicodeEncodeError):
                artifact_io.write_text_atomic(path, "caf\u00e9 " + key, encoding="ascii")
        else:
            with pytest.raises(RuntimeError, match="stop"):
                with artifact_io.atomic_writer(path, mode="w", encoding="utf-8") as handle:
                    handle.write(json.dumps(payload))
                    raise RuntimeError("stop")
        assert (path.read_bytes() if path.exists() else None) == previous
        assert _leftovers(path.parent) == []


@settings(max_examples=40)
@given(text=st.text(max_size=60) | st.lists(st.sampled_from(["a", "\n", "\r\n", "\r", "\u00df", "\u2028", "\t"]), max_size=20).map("".join),
       encoding=st.sampled_from(["utf-8", "utf-16", "utf-8-sig"]), data=st.binary(max_size=200),
       previous=st.none() | st.binary(max_size=20))
def test_atomic_text_and_copy_writes_round_trip_every_byte(text, encoding, data, previous) -> None:
    """929b7dd5 (tests/test_artifact_io.py): a text is written as exactly its encoded bytes, no newline is
    translated; a copy has the bytes and SHA-256 of its source, the source is unchanged, and neither write
    leaves a temporary file."""
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        target = folder / "deep" / "out.json"
        if previous is not None:
            target.parent.mkdir()
            target.write_bytes(previous)
        artifact_io.write_text_atomic(target, text, encoding=encoding)
        assert target.read_bytes() == text.encode(encoding)
        assert _leftovers(target.parent) == []
        source = folder / "source.bin"
        source.write_bytes(data)
        artifact_io.copy_file_atomic(source, target)
        assert target.read_bytes() == data == source.read_bytes()
        assert file_sha256(target) == file_sha256(source) == hashlib.sha256(data).hexdigest()
        assert _leftovers(target.parent) == []
        with artifact_io.atomic_writer(target) as handle:
            handle.write(data[::-1])
        assert target.read_bytes() == data[::-1] and _leftovers(target.parent) == []


@settings(max_examples=30)
@given(seed=st.binary(max_size=48), repeat=st.sampled_from([0, 1, 2, 1000, 21846, 30000, 50000]), tail=st.binary(max_size=8))
def test_a_file_digest_is_the_sha256_of_its_bytes_at_every_size(seed, repeat, tail) -> None:
    """ff51be51: the one chunked file digest, and the copy the candidate contracts keep, equal
    ``hashlib.sha256`` of the whole content for empty files, small files and files longer than the 1 MiB chunk;
    reading does not change the file."""
    data = seed * repeat + tail
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "payload.bin"
        path.write_bytes(data)
        expected = hashlib.sha256(data).hexdigest()
        assert file_sha256(path) == expected == contract_file_sha256(path)
        assert path.read_bytes() == data


TOOLS = ("sumo", "netconvert", "netgenerate", "duarouter")
version_reports = st.fixed_dictionaries({}, optional={"status": st.sampled_from(["pass", "fail", "timeout"]),
                                                      "returncode": st.none() | st.sampled_from([0, 1, -11])})
package_specs = st.none() | st.builds(lambda origin: SimpleNamespace(origin=origin), st.none() | st.text(max_size=20)) | st.just(object())


@given(found=st.fixed_dictionaries({name: st.none() | st.text(min_size=1, max_size=12) for name in TOOLS}),
       versions=st.fixed_dictionaries({name: version_reports for name in TOOLS}),
       packages=st.fixed_dictionaries({"traci": package_specs, "sumolib": package_specs}))
def test_preflight_passes_only_with_every_program_every_version_and_both_packages(found, versions, packages) -> None:
    """590f282b and tests/test_runtime_entry_regressions.py::test_failed_native_versions_cannot_pass_preflight,
    ::test_missing_netconvert_cannot_pass_preflight: the report passes exactly when all four programs are
    found, each version command passed with return code 0 and both Python packages are importable; otherwise
    it is blocked with one warning per defect. The module origins are the origins of the specs that were found,
    and a version is asked only of a program that was found."""
    asked: list[list[str]] = []

    def runner(command, timeout):
        asked.append(command)
        return dict(versions[next(name for name in TOOLS if found[name] == command[0] and [found[name], "--version"] == command)])

    assume(len({value for value in found.values() if value}) == len([value for value in found.values() if value]))
    report = collect_environment_report(which_func=lambda name: found.get(name), version_runner=runner,
                                        package_finder=lambda name: packages[name])
    defects = [f"{name} binary not found" for name in TOOLS if not found[name]]
    defects += [f"{name} version command failed" for name in TOOLS
                if found[name] and not (versions[name].get("status") == "pass" and versions[name].get("returncode") == 0)]
    defects += [f"{name} Python package not importable" for name in ("traci", "sumolib") if packages[name] is None]
    assert report.warnings == defects
    assert report.status == ("blocked" if defects else "pass")
    assert report.claim_status == ("blocked" if defects else "construction-check")
    assert asked == [[found[name], "--version"] for name in TOOLS if found[name]]
    assert set(report.versions) == {name for name in TOOLS if found[name]}
    assert report.python_module_origins == {name: getattr(packages[name], "origin", None) for name in ("traci", "sumolib")}
    assert (report.traci_available, report.sumolib_available) == (packages["traci"] is not None, packages["sumolib"] is not None)
    assert report.python_executable == sys.executable
    document = report.to_dict()
    assert json.loads(json.dumps(document)) == document
    assert (document["sumo_binary"], document["netconvert_binary"]) == (found["sumo"], found["netconvert"])


@settings(max_examples=30)
@given(data=st.binary(max_size=200), status=st.sampled_from(["pass", "fail", "timeout"]), code=st.none() | return_codes,
       outcome=st.sampled_from(["result", "dict", "raise", "mutate"]), binary=st.sampled_from(["sumo", "/opt/sumo/bin/sumo"]))
def test_a_sumo_load_audit_binds_the_source_hash_and_never_passes_a_changed_or_failed_load(
        data, status, code, outcome, binary) -> None:
    """tests/test_sumo_commands.py::test_sumo_load_audit_is_read_only_and_hash_bound (f7b45f4a for the code):
    the audit reports the SHA-256 of the source bytes, never writes the source itself, passes only when the
    load passed with return code 0 and the source still has those bytes, reports a mutation by the command, and
    turns a runner error into a ``fail`` report."""
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "input.net.xml"
        source.write_bytes(data)
        commands: list[list[str]] = []

        def runner(command, *, cwd=None, timeout_seconds=60.0):
            commands.append(command)
            if outcome == "raise":
                raise OSError("no program")
            if outcome == "mutate":
                source.write_bytes(data + b" ")
            result = CommandResult(command=command, cwd=str(cwd), status=status, returncode=code)
            return result.to_dict() if outcome == "dict" else result

        report = sumo_commands.run_sumo_load_audit(net_file=source, output_dir=Path(directory) / "audit",
                                                   sumo_binary=binary, command_runner=runner)
        assert commands and commands[0][:3] == [binary, "-n", str(source.resolve())]
        assert report["source_sha256"] == hashlib.sha256(data).hexdigest()
        assert report["source_network_mutation"] == (outcome == "mutate")
        if outcome != "mutate":
            assert source.read_bytes() == data
        passed = outcome in {"result", "dict"} and status == "pass" and code == 0
        assert report["status"] == ("pass" if passed else "fail")
        if outcome == "raise":
            assert report["command_result"]["returncode"] is None and "OSError" in report["command_result"]["error"]
        else:
            assert report["command_result"]["returncode"] == code
        saved = json.loads(Path(report["report_file"]).read_text(encoding="utf-8"))
        assert saved["status"] == report["status"] and saved["source_sha256"] == report["source_sha256"]
        manifest = json.loads(Path(report["manifest_file"]).read_text(encoding="utf-8"))
        assert manifest["artifacts"][-1]["sha256"] == file_sha256(Path(report["report_file"]))
        missing = sumo_commands.run_sumo_load_audit(net_file=Path(directory) / "absent.net.xml",
                                                    output_dir=Path(directory) / "audit2", command_runner=runner)
        assert missing["status"] == "fail" and "source_sha256" not in missing and len(commands) == 1
