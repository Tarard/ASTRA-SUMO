"""The output mask: what a command prints with ASTRA_MASK_DIR set, and what it does with tokens it gets back."""
from __future__ import annotations

import csv
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import anyio
import pytest

from astra_sumo import cli
from astra_sumo.core.output_mask import OutputMask
from astra_sumo.server import create_server

needs_sumo = pytest.mark.skipif(not shutil.which("netconvert") or not shutil.which("sumo"), reason="SUMO required")

NODES = {"KP_West": (8.5301, 47.3702), "KP17": (8.5341, 47.3702), "KP18": (8.5382, 47.3702), "KP_Ost": (8.5423, 47.3702),
         "KP_Nord": (8.5341, 47.3733)}
EDGES = {"4711#0": ("KP_West", "KP17", 2), "-4711#0": ("KP17", "KP_West", 2), "4711#1": ("KP17", "KP18", 2),
         "-4711#1": ("KP18", "KP17", 2), "4711#2": ("KP18", "KP_Ost", 2), "-4711#2": ("KP_Ost", "KP18", 2),
         "Zubringer": ("KP_Nord", "KP17", 1), "-Zubringer": ("KP17", "KP_Nord", 1)}
COUNTS = {"MQ 0815 Nordring": (137, 151), "MQ-0816": (113, 127), "2203": (31, 43)}
REAL = [*NODES, *EDGES, *COUNTS, "Limmatufer", "0815", "0816", "4711"]


def _table(path: Path, *rows: list[object]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows(rows)
    return path


@pytest.fixture(scope="module")
def city(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("secret city")
    (folder / "n.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{lon}" y="{lat}"/>' for name, (lon, lat) in NODES.items()) + "</nodes>", encoding="utf-8")
    (folder / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{name}" from="{a}" to="{b}" numLanes="{lanes}" speed="13.9" name="Limmatufer"/>'
        for name, (a, b, lanes) in EDGES.items()) + "</edges>", encoding="utf-8")
    subprocess.run(["netconvert", "--node-files", str(folder / "n.nod.xml"), "--edge-files", str(folder / "e.edg.xml"),
                    "--proj.utm", "--output.street-names", "--no-turnarounds", "--output-file", str(folder / "city.net.xml")],
                   check=True, capture_output=True)
    _table(folder / "detectors.csv", ["detector_id", "lon", "lat", "heading_deg", "edge_id"],
           ["MQ 0815 Nordring", 8.5361, 47.37021, 90, ""], ["MQ-0816", 8.5361, 47.37019, 270, ""], ["2203", "", "", "", "Zubringer"])
    _table(folder / "counts.csv", ["detector_id", "begin", "end", "count"],
           *([name, 900 * index, 900 * index + 900, count] for name, row in COUNTS.items() for index, count in enumerate(row)))
    return folder


@pytest.fixture
def private(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "private"
    monkeypatch.setenv("ASTRA_MASK_DIR", str(folder))
    return folder


def _run(capsys, folder: Path, command: list[str], request: dict[str, object]) -> tuple[int, str]:
    path = folder / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    code = cli.main([*command, str(path), "--json"])
    printed = capsys.readouterr()
    assert printed.err == ""
    return code, printed.out


def _assert_no_leak(text: str, *folders: Path) -> None:
    for name in REAL:
        assert not re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text), name
    for folder in folders:
        assert str(folder) not in text and folder.name not in text
    assert not re.search(r"\b(?:8\.5[34]|47\.37)\d*", text)


def _numbers(value: object) -> set[float]:
    if isinstance(value, dict):
        return set().union(*map(_numbers, value.values()))
    if isinstance(value, list):
        return set().union(*map(_numbers, value))
    return {float(value)} if isinstance(value, (int, float)) and not isinstance(value, bool) else set()


@needs_sumo
def test_a_twin_run_prints_no_private_value_and_its_tokens_work_in_the_next_request(city, tmp_path, private, capsys) -> None:
    request = {"net_file": str(city / "city.net.xml"), "detectors_csv": str(city / "detectors.csv"),
               "counts_csv": str(city / "counts.csv"), "completion_seconds": 600}
    code, text = _run(capsys, tmp_path, ["twin", "build"],
                      {**request, "output_dir": str(tmp_path / "first"), "holdout_detectors": ["2203"]})
    result = json.loads(text)
    assert (code, result["status"]) == (0, "measured"), text
    _assert_no_leak(text, city, tmp_path)
    assert not _numbers(result) & {float(count) for row in COUNTS.values() for count in row}
    scores = result["stages"]["comparison"]["scorecards"]
    assert all(name.startswith("DET_") for name in scores["fit"]["per_detector"])
    assert scores["fit"]["per_interval"]["observed_total"] == 528  # a summary stays
    held_out, = scores["holdout"]["per_detector"]

    # The next request holds only tokens of that output; the same request with the real values fits the same twin.
    tokens = {"net_file": result["inputs"]["net_file"]["path"], "detectors_csv": result["inputs"]["detectors"]["path"],
              "counts_csv": result["inputs"]["counts_csv"]["path"], "completion_seconds": 600}
    code, text = _run(capsys, tmp_path, ["twin", "build"],
                      {**tokens, "output_dir": str(tmp_path / "second"), "holdout_detectors": [held_out]})
    assert code == 0 and json.loads(text)["settings"]["holdout_detectors"] == [held_out]
    first, second = (json.loads((tmp_path / name / "twin.manifest.json").read_text(encoding="utf-8")) for name in ("first", "second"))
    assert first["inputs"] == second["inputs"] and first["settings"] == second["settings"]
    assert first["stages"]["comparison"] == second["stages"]["comparison"]

    code, text = _run(capsys, tmp_path, ["twin", "report"],
                      {"run_dirs": [result["stages"]["report"]["health"][0]["run"]], "output_dir": str(tmp_path / "report")})
    assert code == 0
    _assert_no_leak(text, city, tmp_path)


@needs_sumo
@pytest.mark.parametrize("command", [["network", "audit"], ["network", "boundary-completeness"], ["network", "routeability"]])
def test_a_network_audit_prints_no_private_value(city, tmp_path, private, capsys, command) -> None:
    assert cli.main([*command, str(city / "city.net.xml"), str(tmp_path / "audit"), "--json"]) in {0, 1}
    text = capsys.readouterr().out
    assert "EDGE_001" in text and json.loads(text)["status"]
    _assert_no_leak(text, city, tmp_path)
    cli.main([*command, str(city / "city.net.xml"), str(tmp_path / "again")])  # without --json
    _assert_no_leak(capsys.readouterr().out, city, tmp_path)


@needs_sumo
def test_an_mcp_tool_takes_and_returns_tokens(city, tmp_path, private) -> None:
    net = str(city / "city.net.xml")

    async def call(net_file: str) -> str:
        content = await create_server("default").call_tool(
            "astra.network.audit", {"net_file": net_file, "output_dir": str(tmp_path / "audit")})
        return json.dumps(content, default=lambda item: item.model_dump(mode="json"), ensure_ascii=False)

    text = anyio.run(call, net)
    _assert_no_leak(text, city, tmp_path)
    mapping = json.loads((private / "tokens.json").read_text(encoding="utf-8"))
    token, = (token for token, real in mapping.items() if real == str(Path(net).resolve()))
    assert token in text and token in anyio.run(call, token)
    with pytest.raises(Exception, match="unknown token: PATH_999") as refused:
        anyio.run(call, "PATH_999")
    assert str(city) not in str(refused.value)


def _stage(monkeypatch, function) -> None:
    module, name, _description = cli._REQUEST_COMMANDS["twin", "build"]
    monkeypatch.setattr(importlib.import_module(module), name, function)


def test_an_unknown_token_is_refused_before_the_command_runs(tmp_path, private, monkeypatch, capsys) -> None:
    _stage(monkeypatch, lambda **request: pytest.fail("the command ran"))
    code, text = _run(capsys, tmp_path, ["twin", "build"], {"holdout_detectors": ["DET_007"]})
    assert code == 3 and json.loads(text) == {"status": "error", "error": "unknown token: DET_007"}

    ledger = tmp_path / "ledger.json"  # a file the command reads itself
    ledger.write_text('{"edge_id": "EDGE_042"}', encoding="utf-8")
    assert cli.main(["network", "verify-edit", str(ledger), str(tmp_path / "out"), "--json"]) == 3
    assert json.loads(capsys.readouterr().out)["error"] == "unknown token: EDGE_042"
    assert not (tmp_path / "out").exists()


def test_tokens_in_a_file_the_command_reads_itself_are_revealed_in_a_copy(tmp_path, private, monkeypatch, capsys) -> None:
    (tmp_path / "near.txt").write_text("x", encoding="utf-8")
    token = OutputMask(private).mask({"name": "Quai#7"})["name"]
    request = tmp_path / "request.json"
    request.write_text(json.dumps({"edge": f"-{token}", "beside": "near.txt"}), encoding="utf-8")
    before, seen = request.read_bytes(), {}

    def render(*, request_file, output_dir):
        seen.update(json.loads(Path(request_file).read_text(encoding="utf-8")))
        return {"status": "pass"}

    monkeypatch.setattr("astra_sumo.core.motion_review.render_motion_review", render)
    assert cli.main(["review", "motion", str(request), str(tmp_path / "out"), "--json"]) == 0
    capsys.readouterr()
    assert seen == {"edge": "-Quai#7", "beside": str((tmp_path / "near.txt").resolve())}
    assert request.read_bytes() == before


def test_errors_and_program_output_are_masked_and_the_log_holds_what_was_printed(tmp_path, private, monkeypatch, capfd) -> None:
    detectors = _table(tmp_path / "detectors.csv", ["detector_id", "lon", "lat"], ["Quai Nord 3", 8.5361, 47.37021])

    def stage(**request):
        subprocess.run([sys.executable, "-c", "import sys; print('Quai Nord 3'); print('Quai', file=sys.stderr)"], check=True)
        raise ValueError(f"detector 'Quai Nord 3' at 8.5361, 47.37021 is not on an edge: {tmp_path / 'other.xml'}")

    _stage(monkeypatch, stage)
    request = tmp_path / "request.json"
    request.write_text(json.dumps({"detectors_csv": str(detectors)}), encoding="utf-8")
    assert cli.main(["twin", "build", str(request)]) == 3
    printed = capfd.readouterr()
    assert printed.out == ""
    assert printed.err == "error: detector 'DET_001' at [coordinate withheld] is not on an edge: PATH_001\n"
    assert "Quai Nord 3" in (private / "local.log").read_text(encoding="utf-8")
    record, = map(json.loads, (private / "sent.jsonl").read_text(encoding="utf-8").splitlines())
    assert record["command"] == "twin build" and f"error: {record['sent']}\n" == printed.err


def test_rows_series_and_coordinates_are_withheld_and_long_lists_cut(tmp_path) -> None:
    table = _table(tmp_path / "detectors.csv", ["detector_id", "station_name"], ["12", "Am Quai"], ["fit", "Tor 4"])
    mask = OutputMask(tmp_path / "private")
    mask.reveal({"detectors_csv": str(table)})
    masked = mask.mask({
        "status": "measured", "fit": {"MAE": 2.5, "vehicles": 12}, "12": {"bins": 96, "observed_total": 5000},
        "rows": [{"detector_id": "12", "begin": 0, "end": 900, "count": 41, "measured": "43", "more": {"flow": 164}}],
        "holdout": {"bins": 1, "observed_total": 41}, "rounds": [41, 43, None], "hours": {"0": 41, "900": 43},
        "center": {"x": 1.5, "lat": 47.37021}, "shape": "1.50,2.50 3.50,4.50", "node_id": 123456789, "load": {"status": {"arrived": 3}},
        "note": "12 is 2.5 m from Am Quai, not from Tor 44", "edges": [f"edge {number}" for number in range(80)],
    })
    detector = masked["rows"][0]["detector_id"]
    assert detector.startswith("DET_") and masked[detector] == {"bins": 96, "observed_total": 5000}
    assert masked["status"] == "measured" and {"MAE": 2.5, "vehicles": 12} in masked.values()
    assert masked["rows"][0] == {"detector_id": detector, "begin": 0, "end": 900, "count": "[number withheld]", "measured": "[number withheld]",
                                 "more": {"flow": "[number withheld]"}}
    assert masked["load"] == {"status": {"arrived": 3}}
    assert masked["holdout"]["observed_total"] == "[number withheld]"
    assert (masked["rounds"], masked["hours"]) == ("[3 numbers withheld]", {"withheld_numbers": 2})
    assert not re.search(r"41|43|164|47\.|[1-4]\.50|123456789|Quai|Tor 4\b", json.dumps({**masked, "edges": []}))
    assert masked["note"].startswith(f"{detector} is 2.5 m from NAME_")
    assert len(masked["edges"]) == 51 and masked["edges"][-1] == {"withheld_items": 30}
    assert mask.reveal(detector) == "12"


@pytest.mark.parametrize("path", [
    "/data/koblenz/net.xml", "file:///data/koblenz/net.xml", "C:\\data\\koblenz\\net.xml", "C:\\\\data\\\\koblenz\\\\net.xml",
    "c:/data/koblenz/net.xml", "file:///C:/data/koblenz/net.xml", "\\\\server\\koblenz\\net.xml", "~/koblenz/net.xml"])
def test_every_form_of_a_path_inside_a_message_is_one_token(tmp_path, path) -> None:
    mask = OutputMask(tmp_path / "private")
    assert mask.mask_text(f"cannot open '{path}': no edge") == "cannot open 'PATH_001': no edge"
    assert mask.reveal("PATH_001") == path


def test_the_numbers_of_one_detector_are_rounded_and_place_names_of_the_source_are_masked(tmp_path) -> None:
    table = _table(tmp_path / "detectors.csv", ["detector_id"], ["Q7"])
    mask = OutputMask(tmp_path / "private")
    mask.reveal(str(table))
    masked = mask.mask({"per_detector": {"Q7": {"bins": 96, "observed_total": 27494.0, "WAPE": 0.1234}},
                        "approaches": [{"detector_id": "Q7", "counted_peak_per_hour": 2144}], "observed_total": 912345,
                        "warnings": ["worst: 1847 vehicles an hour at Q7 against 1478, after 96 bins"],
                        "note": "Freie und Hansestadt Hamburg, Baumwall, Paris; hamburg"})
    assert masked["per_detector"] == {"DET_001": {"bins": 96, "observed_total": 27000.0, "WAPE": 0.12}}
    assert masked["approaches"] == [{"detector_id": "DET_001", "counted_peak_per_hour": 2100}]
    assert masked["observed_total"] == 912345
    assert masked["warnings"] == ["worst: 1800 vehicles an hour at DET_001 against 1500, after 96 bins"]
    assert not re.search("hamburg|hansestadt|baumwall|paris", masked["note"], re.IGNORECASE)


def test_a_real_name_that_looks_like_a_token_is_never_confused_with_one(tmp_path) -> None:
    table = _table(tmp_path / "detectors.csv", ["detector_id"], ["DET_001"], ["DET_002"])
    mask = OutputMask(tmp_path / "private")
    mask.reveal(str(table))
    masked = mask.mask({"detectors": ["DET_001", "DET_002"]})["detectors"]
    assert masked == ["DET_003", "DET_004"] and mask.reveal(masked) == ["DET_001", "DET_002"]
    late = OutputMask(tmp_path / "private")
    late.reveal(str(_table(tmp_path / "late.csv", ["detector_id"], ["DET_003"])))
    with pytest.raises(ValueError, match="form of a token"):
        late.mask({"detector": "DET_003"})


def test_commands_that_run_at_once_never_share_a_token(tmp_path) -> None:
    code = ("import sys; from astra_sumo.core.output_mask import OutputMask\n"
            "for number in range(15): OutputMask(sys.argv[1]).mask_text(f'Weg{sys.argv[2]}x{number}')")
    runs = [subprocess.Popen([sys.executable, "-c", code, str(tmp_path), str(run)]) for run in range(4)]
    assert [run.wait(timeout=120) for run in runs] == [0] * 4
    mapping = json.loads((tmp_path / "tokens.json").read_text(encoding="utf-8"))
    assert len(mapping) == 60 == len(set(mapping.values()))


def test_the_mask_leaves_libsumo_loadable(tmp_path) -> None:
    """On Windows a DLL that Python loads first, such as sqlite3.dll, is used by SUMO's library in place of its own."""
    pytest.importorskip("libsumo")
    code = ("import sys; from astra_sumo.server import create_server; create_server('default')\n"
            "assert 'astra_sumo.core.output_mask' in sys.modules; import libsumo")
    run = subprocess.run([sys.executable, "-c", code], env={**os.environ, "ASTRA_MASK_DIR": str(tmp_path)},
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr


@pytest.mark.parametrize("setting", [None, ""])
def test_off_the_output_is_unchanged_and_nothing_is_written(tmp_path, monkeypatch, capsys, setting) -> None:
    if setting is None:
        monkeypatch.delenv("ASTRA_MASK_DIR", raising=False)
    else:
        monkeypatch.setenv("ASTRA_MASK_DIR", setting)
    monkeypatch.chdir(tmp_path)
    result = {"status": "measured", "rows": [{"detector_id": "MQ 0815", "begin": 0, "count": 41}],
              "x": 8.5361, "path": str(tmp_path / "net.net.xml"), "token": "DET_001"}
    _stage(monkeypatch, lambda **request: {**result, **request})
    code, text = _run(capsys, tmp_path, ["twin", "build"], {"holdout_detectors": ["DET_009"]})
    assert code == 0
    assert text == json.dumps({**result, "holdout_detectors": ["DET_009"]}, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    assert os.listdir(tmp_path) == ["request.json"]
