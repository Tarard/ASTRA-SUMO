"""A twin that jams says so while it runs, can stop there, and keeps the hours before a stop or a time limit."""
from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from astra_sumo.core import detector_twin, osm_network, twin_calibrators
from astra_sumo.core.command_runner import run_command
from astra_sumo.core.detector_twin import run_detector_twin
from astra_sumo.core.twin_report import gridlock, load_run, report_text, summary_steps, twin_report
from astra_sumo.core.twin_watch import RunWatch, teleport_places

needs_sumo = pytest.mark.skipif(not shutil.which("netconvert") or not shutil.which("sumo"), reason="SUMO required")
needs_signals = pytest.mark.skipif(os.name == "nt", reason="SUMO is asked to end with a signal")
RED_FROM = 5 * 3600
DAY = 10 * 3600


def _write(path: Path, header: list[str], rows: list[list[object]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows([header, *rows])
    return path


@pytest.fixture(scope="module")
def jam(tmp_path_factory) -> dict[str, Path]:
    """One road through a signal that is green until 05:00 and red from then on."""
    folder = tmp_path_factory.mktemp("jam")
    (folder / "n.nod.xml").write_text('<nodes><node id="a" x="8.530" y="47.37"/><node id="b" x="8.538" y="47.37"/><node id="c" x="8.546" y="47.37"/>'
                                      '<node id="t" x="8.554" y="47.37" type="traffic_light"/><node id="z" x="8.562" y="47.37"/></nodes>',
                                      encoding="utf-8")
    (folder / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{a}{b}" from="{a}" to="{b}" numLanes="1" speed="13.9"/>' for a, b in ("ab", "bc", "ct", "tz")) + "</edges>",
        encoding="utf-8")
    net = folder / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(folder / "n.nod.xml"), "--edge-files", str(folder / "e.edg.xml"),
                    "--proj.utm", "--output-file", str(net)], check=True, capture_output=True)
    signals = folder / "signals.add.xml"
    signals.write_text(f'<additional><tlLogic id="t" type="static" programID="closed" offset="0"><phase duration="{RED_FROM}" state="G"/>'
                       f'<phase duration="{10 * DAY}" state="r"/></tlLogic></additional>', encoding="utf-8")
    bins = range(0, DAY, 900)
    return {"net": net, "signals": signals,
            "detectors": _write(folder / "detectors.csv", ["detector_id", "edge_id"], [["in", "ab"], ["out", "tz"]]),
            "counts": _write(folder / "counts.csv", ["detector_id", "begin", "end", "count"],
                             [[name, at, at + 900, 40] for name in ("in", "out") for at in bins])}


def _twin(jam: dict[str, Path], output: Path, second_zero: str | None = None, **supply: object) -> dict:
    return run_detector_twin(
        net_file=jam["net"], detectors_csv=jam["detectors"], counts_csv=jam["counts"], output_dir=output, completion_seconds=300,
        fit_method="calibrators", holdout_detectors=["out"], second_zero=second_zero,
        supply={"signal_program_file": str(jam["signals"]), "unserved_phases": "keep", "time_to_teleport_s": -1, **supply})


@needs_sumo
def test_a_jammed_day_is_measured_and_gridlock_is_its_first_warning(jam, tmp_path, capfd) -> None:
    report = _twin(jam, tmp_path / "twin")
    assert (report["status"], report["reason"]) == ("measured", "")
    verdict = report["stages"]["run"]["gridlock"]
    assert verdict["gridlock"] and RED_FROM <= verdict["onset_s"] <= RED_FROM + 1800
    assert report["warnings"][0].startswith(f"gridlock from {verdict['onset']}")
    # The same verdict as the report's own, and nothing but the result belongs on stdout.
    assert report["stages"]["report"]["headline"]["gridlock"]["onsets"] == [verdict["onset"]]
    out, err = capfd.readouterr()
    assert out == "" and "fitting routes" in err and "driving 00:00" in err


@needs_sumo
@needs_signals
def test_a_run_can_stop_at_gridlock_and_reports_the_hours_before(jam, tmp_path, monkeypatch, capfd) -> None:
    monkeypatch.setattr(twin_calibrators, "WATCH_EVERY_S", 0.02)
    report = _twin(jam, tmp_path / "twin", stop_at_gridlock=True)
    assert (report["status"], report["reason"]) == ("blocked", "stopped_at_gridlock")
    until, run = report["window"]["complete_until"], report["stages"]["run"]
    assert until % 3600 == 0 and RED_FROM + 3600 <= until <= run["simulated_until_s"] < DAY
    assert report["warnings"][0].startswith("gridlock from 05:") and "stopped at gridlock at simulated time" in report["warnings"][1]
    # The files were closed, so the hours before are compared and reported; the road was free until 05:00.
    assert run["calibrators"]["counted"] == 40 * until // 900
    headline = report["stages"]["report"]["headline"]
    assert headline["gridlock"]["runs_with_gridlock"] == 1
    assert report["stages"]["comparison"]["scorecards"]["holdout"]["per_interval"]["bins"] == until // 900
    assert "The run stops here" in capfd.readouterr().err
    # The same report can be made again from the folder.
    assert twin_report([load_run(tmp_path / "twin")])["headline"] == headline


@needs_sumo
@needs_signals
def test_the_time_limit_is_named_and_keeps_the_complete_hours(jam, tmp_path, monkeypatch) -> None:
    def limited(command, **options):
        """The time limit strikes once 03:30 is written, however fast this machine is."""
        if "-c" not in command:
            return run_command(command, **options)
        summary = options["cwd"] / "summary.xml"
        options.update(watch=lambda: "limit" if (steps := summary_steps(summary, unfinished=True)) and steps[-1].time >= 12600 else "",
                       watch_every_seconds=0.02)
        result = run_command(command, **options)
        assert result.status == "stopped"
        return result.model_copy(update={"status": "timeout"})

    monkeypatch.setattr(twin_calibrators, "run_command", limited)
    report = _twin(jam, tmp_path / "twin")
    assert (report["status"], report["reason"]) == ("blocked", "time_limit_reached")
    assert any(text.startswith("time limit of 3600 s reached at simulated time") for text in report["warnings"])
    assert report["window"]["complete_until"] >= 10800 and report["stages"]["comparison"]["status"] == "measured"
    assert report["stages"]["report"]["status"] == "measured"


@needs_sumo
@needs_signals
def test_runs_that_stopped_at_different_hours_are_reported_up_to_the_first_stop(jam, tmp_path) -> None:
    """Seeds and folds of a jammed day stop at different hours, and one may finish: they still belong into one report."""
    folders = []
    for seed, end in ((1, None), (2, 7 * 3600), (3, 6 * 3600)):
        folder = tmp_path / f"seed-{seed}"
        report = run_detector_twin(net_file=jam["net"], detectors_csv=jam["detectors"], counts_csv=jam["counts"], output_dir=folder,
                                   completion_seconds=300, fit_method="calibrators", holdout_detectors=["out"], seed=seed,
                                   supply={"signal_program_file": str(jam["signals"]), "unserved_phases": "keep"})
        if end is not None:  # as a stop would have left it
            report["window"]["complete_until"] = end
        folders.append((folder, report))
    runs = [load_run(folder, report) for folder, report in folders]
    together = twin_report(runs)
    assert together["read_up_to"]["hour"] == "06:00" and together["read_up_to"]["planned"] == "10:00"
    assert together["read_up_to"]["complete_hours_of_each_run"] == ["10:00", "07:00", "06:00"]
    assert together["headline"]["gridlock"]["runs"] == 3
    assert "read up to 06:00 of 10:00" in report_text(together) and "10:00, 07:00, 06:00" in report_text(together)
    # A baseline that stopped earliest shortens both sides; runs of another day are still refused.
    against = twin_report([load_run(*folders[0])], baseline=[replace(runs[2], manifest={**runs[2].manifest, "settings": runs[0].manifest["settings"]})])
    assert against["read_up_to"]["hour"] == "06:00"
    other_day = replace(runs[1], manifest={**runs[1].manifest, "window": {**runs[1].manifest["window"], "end": 8 * 3600}})
    with pytest.raises(ValueError, match="same window"):
        twin_report([runs[0], other_day])
    assert "read_up_to" not in twin_report([runs[0]])


def test_stopping_is_refused_where_sumo_could_only_be_killed(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(detector_twin, "CAN_ASK_TO_STOP", False)
    tables = {name: _write(tmp_path / f"{name}.csv", ["detector_id"], []) for name in ("net_file", "detectors_csv", "counts_csv")}
    with pytest.raises(ValueError, match="Windows"):
        run_detector_twin(**tables, output_dir=tmp_path / "twin", fit_method="calibrators", supply={"stop_at_gridlock": True})


@needs_sumo
def test_stop_at_gridlock_is_refused_where_it_would_be_ignored(jam, tmp_path) -> None:
    for method, value in (("dynamic", True), ("calibrators", "yes")):
        with pytest.raises(ValueError, match="stop_at_gridlock"):
            run_detector_twin(net_file=jam["net"], detectors_csv=jam["detectors"], counts_csv=jam["counts"],
                              output_dir=tmp_path / method, fit_method=method, supply={"stop_at_gridlock": value})


def _records(times: range, standing_from: int) -> str:
    return "<summary>" + "".join(
        f'<step time="{at}.00" running="100" halting="{80 if at >= standing_from else 5}" waiting="0" teleports="0" '
        f'meanSpeed="{0.5 if at >= standing_from else 10}"/>' for at in times)


def test_the_watch_reads_a_file_that_is_still_written_and_warns_once(tmp_path) -> None:
    said: list[str] = []
    watch = RunWatch(tmp_path, begin=0, end=36000, say_every_s=0, tell=said.append)
    assert watch() == "" and said == []  # nothing is written yet
    text = _records(range(0, 7 * 3600, 30), 6 * 3600)
    (tmp_path / "summary.xml").write_text(text[:text.index('time="22500.00"')], encoding="utf-8")  # cut inside a record
    # The clock is that of the last record, the numbers are those of the last full quarter hour.
    assert watch() == "" and said == ["06:14 of 10:00 simulated; at 06:00 100 vehicles drove, 80 of them stood, 0 waited to enter; "
                                      "0 teleports so far"]
    # Three standing quarter hours are not a gridlock: many runs recover from that.
    (tmp_path / "summary.xml").write_text(_records(range(0, 6 * 3600 + 2700, 30), 6 * 3600), encoding="utf-8")
    assert watch() == "" and not any("gridlock" in line for line in said)
    (tmp_path / "summary.xml").write_text(text, encoding="utf-8")
    (tmp_path / "sumo.log").write_text(
        "Warning: Teleporting vehicle 'v'; waited too long (jam), lane='main#2_1', time=21700.00.\n"
        "Warning: Teleporting vehicle 'w'; waited too long, from edge 'side':0, time=21800.26.\n"
        "Warning: Teleporting vehicle 'x'; waited too long (yield), lane='main#2_0', time=21900.00.\n", encoding="utf-8")
    assert watch() == "" and watch() == ""
    jams = [line for line in said if line.startswith("gridlock from 06:00")]
    assert len(jams) == 1 and "main#2 (2), side (1)" in jams[0]
    assert RunWatch(tmp_path, begin=0, end=36000, stop_at_gridlock=True, tell=said.append)() == "stopped_at_gridlock"
    assert teleport_places(tmp_path / "sumo.log", begin=0, end=21750) == [("main#2", 1)]


@needs_sumo
@needs_signals
def test_a_gridlock_later_than_the_last_complete_hour_still_ends_the_hours_that_count(jam, tmp_path, monkeypatch) -> None:
    """Stopped at 06:40 for a jam that began at 05:30: 06:00 is the last complete hour, and only two standing quarters lie before it."""
    monkeypatch.setattr(twin_calibrators, "WATCH_EVERY_S", 0.02)
    report = _twin(jam, tmp_path / "twin", stop_at_gridlock=True)
    summary = tmp_path / "twin/run/summary.xml"
    summary.write_text(_records(range(0, 6 * 3600 + 2400, 30), 5 * 3600 + 1800) + "</summary>", encoding="utf-8")
    report["window"]["complete_until"] = 6 * 3600
    again = twin_report([load_run(tmp_path / "twin", report)])["headline"]["gridlock"]
    assert (again["runs_with_gridlock"], again["onsets"]) == (1, ["05:30"])


def test_without_a_night_the_watch_gives_no_verdict(tmp_path) -> None:
    (tmp_path / "summary.xml").write_text(_records(range(7 * 3600, 10 * 3600, 30), 7 * 3600), encoding="utf-8")
    said: list[str] = []
    assert RunWatch(tmp_path, begin=7 * 3600, end=36000, stop_at_gridlock=True, tell=said.append)() == "" and said == []


def test_records_between_the_quarter_hours_do_not_change_the_verdict(tmp_path) -> None:
    fine, coarse = tmp_path / "fine.xml", tmp_path / "coarse.xml"
    for path, step in ((fine, 30), (coarse, 900)):
        path.write_text(_records(range(0, 8 * 3600, step), 6 * 3600) + "</summary>", encoding="utf-8")
    assert gridlock(fine, begin=0, end=36000) == gridlock(coarse, begin=0, end=36000)
    assert gridlock(fine, begin=0, end=36000)["onset"] == "06:00"


@needs_signals
def test_a_command_is_asked_to_end_before_it_is_killed(tmp_path) -> None:
    script = tmp_path / "slow.py"
    script.write_text("import signal, sys, time, pathlib\n"
                      "def end(*_):\n    pathlib.Path('closed').write_text('yes')\n    sys.exit(0)\n"
                      "signal.signal(signal.SIGTERM, end)\npathlib.Path('ready').write_text('')\ntime.sleep(60)\n", encoding="utf-8")
    ready = tmp_path / "ready"
    result = run_command([sys.executable, str(script)], cwd=tmp_path, timeout_seconds=30, grace_seconds=10,
                         watch=lambda: "enough" if ready.exists() else "", watch_every_seconds=0.05)
    assert (result.status, result.error, result.returncode) == ("stopped", "enough", None)
    assert (tmp_path / "closed").read_text(encoding="utf-8") == "yes"


def _download(monkeypatch, failures: list[Exception]) -> tuple[list[float], object]:
    pauses: list[float] = []
    monkeypatch.setattr(osm_network.time, "sleep", pauses.append)

    def answer(query: str, **_options: object) -> bytes:
        if failures:
            raise failures.pop(0)
        return b'<osm version="0.6"><node id="1" lat="51.0" lon="13.7"/></osm>'

    def run() -> object:
        return osm_network.robust_download_osm(osm_network.parse_bbox("13.70,51.00,13.71,51.01"), timeout_seconds=1, historical_date=None,
                                               overpass_url="https://example.test", user_agent="test", download_func=answer)
    return pauses, run


def _http(code: int) -> Exception:
    return osm_network.error.HTTPError("https://example.test", code, "x", None, None)


def test_a_busy_map_server_is_asked_again_with_growing_pauses(monkeypatch, capsys) -> None:
    pauses, run = _download(monkeypatch, [_http(502), _http(504), _http(429)])
    assert run()[1]["retry_count"] == 3
    assert pauses == [5.0, 15.0, 45.0]
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.count("asking again") == 3


def test_a_map_server_that_stays_away_leaves_the_user_with_a_way_on(monkeypatch) -> None:
    pauses, run = _download(monkeypatch, [_http(502)] * 20)
    with pytest.raises(RuntimeError, match="source_osm_path"):
        run()
    assert 240 <= sum(pauses) <= 420 and pauses == sorted(pauses)
    pauses, run = _download(monkeypatch, [_http(400)] * 20)
    with pytest.raises(RuntimeError, match="after 1 attempts.*refuses"):
        run()
    assert pauses == []


def test_the_night_is_found_by_the_clock_of_a_day_that_starts_at_six(tmp_path) -> None:
    """Counts of 06:00 to 06:00, second 0 is 06:00: the morning is slow (5 m/s), the night free (10 m/s), and from 14:00 to
    16:00 the traffic stands at 3 m/s. Seconds 01 to 05 h are 07 to 11 h of the day, and beside them 3 m/s is no gridlock."""
    def record(at: int) -> str:
        clock = (at // 3600 + 6) % 24
        jam, speed = 14 <= clock < 16, 3 if 14 <= clock < 16 else 5 if clock >= 6 else 10
        return (f'<step time="{at}" running="100" halting="{80 if jam else 5}" waiting="0" teleports="0" meanSpeed="{speed}"/>')

    day, short = tmp_path / "summary.xml", tmp_path / "short.xml"
    day.write_text("<summary>" + "".join(map(record, range(0, 86400, 900))) + "</summary>", encoding="utf-8")
    verdict = gridlock(day, begin=0, end=86400, second_zero=6 * 3600)
    assert (verdict["gridlock"], verdict["onset_s"], verdict["onset"]) == (True, 8 * 3600, "14:00")
    assert gridlock(day, begin=0, end=86400)["gridlock"] is False
    # 06:00 to 12:00 has no night to compare with: no verdict, instead of one against the morning.
    short.write_text("<summary>" + "".join(map(record, range(0, 6 * 3600, 900))) + "</summary>", encoding="utf-8")
    assert gridlock(short, begin=0, end=6 * 3600, second_zero=6 * 3600)["reason"] == "the_window_has_no_traffic_between_01_and_05_h"
    said: list[str] = []
    RunWatch(tmp_path, begin=0, end=86400, tell=said.append, second_zero=6 * 3600)()
    assert len(said) == 1 and said[0].startswith("gridlock from 14:00")


@needs_sumo
def test_the_build_takes_the_time_of_day_from_the_source_of_the_counts(jam, tmp_path, capfd) -> None:
    tables = tmp_path / "tables"
    tables.mkdir()
    counts = shutil.copy(jam["counts"], tables / "counts.csv")
    source = {"window_begin": "2026-11-30T23:00", "window_end": "2026-12-01T09:00", "counts_csv": str(counts)}
    (tables / "source.json").write_text(json.dumps(source), encoding="utf-8")
    report = _twin({**jam, "counts": counts}, tmp_path / "twin")
    assert (report["window"]["second_zero_s"], report["window"]["second_zero_from"]) == (23 * 3600, "source.json")
    verdict = report["stages"]["run"]["gridlock"]
    # The signal turns red at second 5 h, which is 04:00 of the next day; the clock runs on over midnight.
    assert RED_FROM <= verdict["onset_s"] <= RED_FROM + 1800 and verdict["onset"].startswith("28:")
    assert report["stages"]["report"]["headline"]["gridlock"]["onsets"] == [verdict["onset"]]
    assert "driving 23:00 to 33:05" in capfd.readouterr().err
    # From 06:00 there is no night: the same jam gets no verdict, and nothing in the output may read as "no gridlock".
    report = _twin({**jam, "counts": counts}, tmp_path / "day", second_zero="06:00", stop_at_gridlock=detector_twin.CAN_ASK_TO_STOP)
    reason = "the_window_has_no_traffic_between_01_and_05_h"
    assert report["stages"]["run"]["gridlock"] == {"value": "unknown", "reason": reason} == report["stages"]["report"]["headline"]["gridlock"]
    assert f"| Gridlock | no verdict ({reason}); this does not say that the traffic flowed |" in report_text(report["stages"]["report"])
    assert any(text.startswith("no verdict on gridlock")
               and text.endswith("stop_at_gridlock could not act") == detector_twin.CAN_ASK_TO_STOP for text in report["warnings"])
    read = detector_twin._second_zero
    assert read("06:00", [counts]) == (6 * 3600, "request") and read(None, [jam["counts"]]) == (0, "assumed_midnight")
    # A table that was rewritten to other seconds does not fit the window of its source.json any more.
    _write(counts, ["detector_id", "begin", "end", "count"], [["in", 23 * 3600, 24 * 3600, 5]])
    assert read(None, [counts]) == (0, "assumed_midnight")
    with pytest.raises(ValueError, match="06:00"):
        read("6 o'clock", [counts])
