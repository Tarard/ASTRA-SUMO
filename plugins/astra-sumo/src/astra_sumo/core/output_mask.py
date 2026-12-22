"""Mask what ``astra`` prints, for a language model that works on a city's non-public data.

The mask is on when ``ASTRA_MASK_DIR`` names a local folder. Names, ids and paths in a result become tokens
(``DET_001``, ``EDGE_042``, ``PATH_003``), and a token in a request or an argument becomes the real value again
before the command runs. Coordinates, lists of numbers and the numbers of a single time bin are withheld,
and the numbers of one detector are rounded to two digits.

A word is printed as it is only when the package's own source uses it and no input file uses it as a name, so a
name the mask has not met is masked too. The folder holds ``tokens.json`` (the mapping), ``sent.jsonl`` (what was
printed) and ``local.log`` (what SUMO programs wrote to the terminal). None of them is ever printed.

This reduces what is sent; it does not make it anonymous. The structure of the data can still give the city away, and
a station's total and peak can still find it in a table that holds them (measured: docs/mcp-tool-catalog.md). It masks
what the commands print and nothing else: a program with a shell can still open the files themselves.
"""

from __future__ import annotations

import contextlib
import csv
import functools
import gzip
import hashlib
import html
import json
import math
import os
import re
import sys
import time
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .artifact_io import write_json_atomic

ENVIRONMENT_VARIABLE = "ASTRA_MASK_DIR"
MAX_ITEMS = 50  # a longer list, table or text is cut: the reader gets a summary, not the table

_TOKEN = re.compile(r"(?<![^\W_])(?:DET|EDGE|LANE|JUNCTION|TLS|NAME|PATH)_\d{3,}(?!\d)")
_ABSOLUTE = r"(?:file:/{2,3}|~[\\/]|[A-Za-z]:[\\/]{1,2}|[\\/]{1,2})(?=\w|\.)"
_SCAN = re.compile(
    r"(?P<url>[A-Za-z][\w+.-]*://(?<!file://)[^\s\"'<>|]+)"
    rf"|(?P<path>(?<![\w./\\]){_ABSOLUTE}[^\s\"'<>|]*)"
    r"|(?P<keep>(?<!\w)(?:[0-9a-f]{64}|\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?)(?!\w))"
    r"|(?P<pair>-?\d+\.\d+(?:\s*[,; ]\s*-?\d+\.\d+)+)"
    r"|(?P<labelled>\b(?:lon|lat|x|y|longitude|latitude)\s*[=:]\s*-?\d+(?:\.\d+)?)"
    r"|(?P<decimal>(?<![\w.])\d+\.\d+(?!\w|\.\d))"
    r"|(?P<word>\w+)")
_ALNUM = re.compile(r"[^\W_]+")
_WORD = re.compile(r"\w+")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_DECIMAL = re.compile(r"\d+\.\d")
_SEPARATOR = re.compile(r"[\\/]")
_COORDINATE_KEYS = frozenset(
    "x y lon lat lng longitude latitude west south east north easting northing xmin ymin xmax ymax minx miny maxx maxy".split())
_PLACES = frozenset("hamburg paris zurich dresden berlin ingolstadt germany german france french".split())
_BIN_KEYS = frozenset("begin end begin_s end_s hour minute time timestamp date datetime start interval_begin".split())
_BIN_NUMBERS = _BIN_KEYS | frozenset("interval interval_s interval_end simulation_end warmup_s seed bins".split())
_XML_NAMES = re.compile(r"<(edge|junction|tlLogic|inductionLoop|e1Detector|instantInductionLoop|laneAreaDetector|e2Detector"
                        r"|entryExitDetector|e3Detector|calibrator|interval|node|way)\s([^>]*)>")
_XML_TAG = re.compile(r"<(?:param key|tag k)=\"(?:name|[\w:]*_name|name:\w+|ref)\" (?:value|v)=\"([^\"]*)\"")
_XML_ATTRIBUTE = re.compile(r"(?<!\S)(id|name)=\"([^\"]*)\"")
_XML_KINDS = {"edge": "EDGE", "way": "EDGE", "junction": "JUNCTION", "node": "JUNCTION", "tlLogic": "TLS"}
_ID_COLUMN = re.compile(r"(?:ids?|names?|edges?|lanes?|detectors?|stations?|sensors?|junctions?|nodes?|intersections?"
                        r"|signals?|streets?|roads?)$")
_KIND_OF_COLUMN = (("DET", ("detector", "station", "sensor")), ("LANE", ("lane",)), ("EDGE", ("edge",)),
                   ("JUNCTION", ("junction", "node", "intersection")), ("TLS", ("signal", "tls")))


class MaskError(ValueError):
    """A refusal whose message holds only what the caller wrote; it is printed as it is."""


@functools.cache
def _vocabulary() -> frozenset[str]:
    """Every word of the package's source: the result keys, status words and prose a command can print."""
    words: set[str] = set()
    for source in Path(__file__).resolve().parents[1].rglob("*.py"):
        words.update(re.findall(r"\w+", source.read_text(encoding="utf-8")))
    # The source also names cities and streets, in its data adapters and comments: a capitalised word that is never
    # written small is taken for such a name.
    return frozenset(word for word in words if word.isascii() and _PLACES.isdisjoint(word.lower().split("_"))
                     and not (re.fullmatch(r"[A-Z][a-z]+", word) and word.lower() not in words))


@contextlib.contextmanager
def _locked(handle: Any) -> Iterator[None]:
    """Hold the lock on an open file; the system releases it when the process ends, however it ends."""
    if os.name == "nt":
        import msvcrt

        deadline = time.monotonic() + 120
        while True:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_EX)
        yield  # closing the file releases it


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _rounded(value: float) -> float:
    """Two significant digits, so the exact figure is not sent; total and peak together still tell stations apart."""
    return type(value)(float(f"{value:.2g}")) if math.isfinite(value) else value


def _core(name: str) -> str:
    """``name`` without the punctuation around it, so ``-E5`` and ``E5`` are ``-EDGE_001`` and ``EDGE_001``."""
    parts = list(_ALNUM.finditer(name))
    return name[parts[0].start():parts[-1].end()] if parts else ""


def _exists(text: str) -> bool:
    try:
        return bool(text.strip()) and len(text) < 4096 and Path(text).exists()
    except (OSError, ValueError):
        return False


class OutputMask:
    """One command's mask: ``reveal`` what it is given, run it, then ``mask`` what it returns."""

    def __init__(self, folder: str | Path) -> None:
        self.folder = Path(folder).expanduser().resolve()
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._names: dict[str, str] = {}  # real name -> kind of token, from the files the command read
        self._longest = 0
        self._paths: dict[str, str] = {}  # path as the request wrote it -> absolute path
        self._read: set[Path] = set()
        self._issued: dict[str, str] = {}  # real value -> token
        self._last: dict[str, int] = {}  # kind of token -> highest number given out
        self._long_paths: list[str] = []  # the paths to look for inside a text, longest first
        with self._mapping():
            pass  # a folder that cannot be used is refused before the command runs

    # The local files ------------------------------------------------------------------------------------------------

    @contextlib.contextmanager
    def _mapping(self) -> Iterator[dict[str, str]]:
        """Token -> real value, saved at the end when it grew. One process at a time, so no token is given out twice.

        Not SQLite: on Windows, Python's sqlite3.dll loaded before SUMO's own keeps ``import libsumo`` from working.
        """
        path = self.folder / "tokens.json"
        with (self.folder / "tokens.lock").open("a+b") as lock, _locked(lock):
            tokens = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            before = len(tokens)
            yield tokens
            if len(tokens) > before:
                write_json_atomic(path, tokens)

    def log_sent(self, command: str, text: str) -> None:
        record = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "command": command, "sent": text}
        with (self.folder / "sent.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    @contextlib.contextmanager
    def program_output_withheld(self) -> Iterator[None]:
        """Send what SUMO programs write straight to the terminal to ``local.log`` instead."""
        with (self.folder / "local.log").open("a", encoding="utf-8") as log:
            for stream in (sys.stdout, sys.stderr):
                if stream is not None:
                    stream.flush()
            saved = [os.dup(1), os.dup(2)]
            try:
                os.dup2(log.fileno(), 1)
                os.dup2(log.fileno(), 2)
                with contextlib.redirect_stderr(log):
                    yield
            finally:
                for number, descriptor in enumerate(saved, start=1):
                    os.dup2(descriptor, number)
                    os.close(descriptor)

    # Requests: tokens to real values ----------------------------------------------------------------------------------

    def reveal(self, value: Any, *, files: bool = True) -> Any:
        """``value`` with every token replaced by what it stands for; a token that was never issued is refused.

        ``files``: also in the JSON files it names, which the command then reads as a revealed copy.
        """
        with self._mapping() as real_of:
            pass
        revealed = self._reveal(value, real_of, files)
        self._note(revealed, Path.cwd(), files)
        return revealed

    def _reveal(self, value: Any, real_of: dict[str, str], files: bool) -> Any:
        if isinstance(value, dict):
            return {self._reveal(key, real_of, False): self._reveal(item, real_of, files) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._reveal(item, real_of, files) for item in value]
        if not isinstance(value, str):
            return value

        def real(match: re.Match[str]) -> str:
            if match[0] not in real_of:
                raise MaskError(f"unknown token: {match[0]}")
            return real_of[match[0]]

        text = _TOKEN.sub(real, value)
        return self._revealed_file(text, real_of) if files and text.endswith(".json") and _exists(text) else text

    def _revealed_file(self, name: str, real_of: dict[str, str]) -> str:
        """A JSON file a command reads itself: with tokens in it, the command gets a revealed copy."""
        path = Path(name)
        text = path.read_text(encoding="utf-8")
        if not _TOKEN.search(text):
            return name

        def absolute(value: Any) -> Any:  # a path in the file is relative to the file, which the copy is not
            if isinstance(value, dict):
                return {key: absolute(item) for key, item in value.items()}
            if isinstance(value, list):
                return [absolute(item) for item in value]
            if isinstance(value, str) and value and _exists(str(path.parent / value)):
                return str((path.parent / value).resolve())
            return value

        content = json.dumps(absolute(self._reveal(json.loads(text), real_of, False)), ensure_ascii=False, indent=2)
        folder = self.folder / "requests"
        folder.mkdir(exist_ok=True)
        copy = folder / f"{hashlib.sha256(content.encode('utf-8')).hexdigest()[:16]}.json"
        copy.write_text(content, encoding="utf-8")
        return str(copy)

    # Names of the files a command reads ---------------------------------------------------------------------------------

    def _note(self, value: Any, base: Path, files: bool) -> None:
        """Remember the paths of a request; the names inside the files are read before the result is masked."""
        if isinstance(value, dict):
            for item in value.values():
                self._note(item, base, files)
        elif isinstance(value, (list, tuple)):
            for item in value:
                self._note(item, base, files)
        elif isinstance(value, str) and value:
            for text in {value, value.split("=", 1)[-1]}:  # --net NAME=NET_FILE
                if text and (_SEPARATOR.search(text) or re.search(r"\.[A-Za-z]\w{0,9}$", text) or _exists(str(base / text))):
                    path = (base / text).resolve()
                    new = text not in self._paths
                    self._paths[text] = self._paths[str(path)] = str(path)
                    if files and new and path.suffix == ".json" and path.is_file():
                        with contextlib.suppress(ValueError):
                            self._note(json.loads(path.read_text(encoding="utf-8")), path.parent, False)

    def _collect(self, result: Any) -> None:
        """Read the names in the files of the request, in its folders and in the files the result points to."""
        files: list[Path] = []
        for text in set(self._paths.values()):
            path = Path(text)
            if path.is_dir():
                files += [item for item in path.iterdir() if item.name.endswith((".csv", ".net.xml", ".add.xml"))]
            else:
                files.append(path)
        stack = [result]
        while stack:
            value = stack.pop()
            if isinstance(value, dict):
                stack.extend(value.values())
            elif isinstance(value, (list, tuple)):
                stack.extend(value)
            elif isinstance(value, str) and value.endswith((".csv", ".net.xml", ".add.xml")) and _exists(value):
                files.append(Path(value))
        for path in files:
            path = path.resolve()
            if path in self._read or not path.is_file():
                continue
            self._read.add(path)
            names = path.name.lower().removesuffix(".gz")
            if names.endswith((".xml", ".osm", ".csv")):
                opener = gzip.open if path.suffix == ".gz" else open
                with opener(path, "rt", encoding="utf-8-sig", errors="replace", newline="") as handle:
                    for name, kind in _csv_names(handle) if names.endswith(".csv") else _xml_names(handle):
                        self._add_name(name, kind)
        self._longest = max(map(len, self._names), default=0)

    def _add_name(self, name: str, kind: str) -> None:
        if name.startswith(":"):  # inside a junction, whose own name is read too
            return
        name = _core(name)
        if name and name.lower() not in {"true", "false"}:
            self._names.setdefault(name, kind)

    # Results: real values to tokens ---------------------------------------------------------------------------------------

    def mask(self, result: Any) -> Any:
        """A copy of ``result`` for the reader: names, ids and paths as tokens, coordinates and rows withheld."""
        self._collect(result)
        with self._tokens():
            return self._mask(result, "", row=False)

    def mask_result(self, result: Any) -> Any:
        """``mask`` for what a command returns: a dict, or the tool model, whose field names stay."""
        if not hasattr(result, "model_dump"):
            return self.mask(result)
        fields = result.model_dump(mode="json")
        self._collect(fields)
        with self._tokens():
            return type(result).model_validate({
                key: value if key == "status" and value in _vocabulary() else self._mask(value, key, row=False)
                for key, value in fields.items()})

    def mask_text(self, text: str) -> str:
        self._collect(None)
        with self._tokens():
            return self._mask_text(text)

    @contextlib.contextmanager
    def _tokens(self) -> Iterator[None]:
        with self._mapping() as real_of:
            self._issued = {real: token for token, real in real_of.items()}
            self._last = {}
            for token in self._issued.values():
                kind, number = token.rsplit("_", 1)
                self._last[kind] = max(self._last.get(kind, 0), int(number))
            self._long_paths = sorted(filter(_SEPARATOR.search, self._paths), key=len, reverse=True)
            clash = next((token for token in self._issued.values() if token in self._names), None)
            if clash:
                raise MaskError("an input file uses a name of the form of a token that was already given out; "
                                   f"start again with an empty {ENVIRONMENT_VARIABLE}")
            yield
            real_of.update((token, real) for real, token in self._issued.items())

    def _token(self, real: str, kind: str) -> str:
        if real not in self._issued:
            number = self._last.get(kind, 0) + 1
            while f"{kind}_{number:03d}" in self._names:
                number += 1
            self._last[kind] = number
            self._issued[real] = f"{kind}_{number:03d}"
        return self._issued[real]

    def _mask(self, value: Any, key: str, *, row: bool) -> Any:
        if value is None or isinstance(value, bool):
            return value
        if _is_number(value):
            if _COORDINATE_KEYS & set(key.lower().split("_")):
                return "[coordinate withheld]"
            if isinstance(value, int) and re.search(r"(?:^|_)ids?$", key):
                return self._token(str(value), "NAME")
            return "[number withheld]" if row and key not in _BIN_NUMBERS else value
        if isinstance(value, dict):
            return self._mask_dict(value, row=row)
        if isinstance(value, (list, tuple, set, frozenset)):
            items = list(value)
            if any(map(_is_number, items)) and all(item is None or _is_number(item) for item in items):
                return f"[{len(items)} numbers withheld]"
            shown = [self._mask(item, key, row=row or isinstance(item, dict) and _is_row(item))
                     for item in items[:MAX_ITEMS]]
            return shown + [{"withheld_items": len(items) - MAX_ITEMS}] if len(items) > MAX_ITEMS else shown
        text = str(value)
        if _COORDINATE_KEYS & set(key.lower().split("_")) and re.search(r"\d", text):
            return "[coordinate withheld]"
        if row and key not in _BIN_NUMBERS and _NUMBER.fullmatch(text) and not _ID_COLUMN.search(key):
            return "[number withheld]"  # a row read from a CSV file holds its counts as text
        return self._mask_text(text)

    def _mask_dict(self, mapping: dict[Any, Any], *, row: bool, station: bool = False) -> dict[str, Any]:
        bin_row = row or _is_row(mapping)
        station = station or any("detector_id" in str(key) for key in mapping)
        items = list(mapping.items())
        if items and all(re.fullmatch(r"[\d.:\- ]+", str(key)) and _is_number(item) for key, item in items):
            return {"withheld_numbers": len(items)}  # a series keyed by time
        masked: dict[str, Any] = {}
        names = withheld = 0
        for key, item in items:
            key = str(key)
            if key == "status" and isinstance(item, str) and item in _vocabulary():
                masked[key] = item
                continue
            shown = self._mask_text(key, is_key=True)
            if shown != key:
                names += 1
                if names > MAX_ITEMS:
                    withheld += 1
                    continue
                while shown in masked:
                    shown += "'"
            if isinstance(item, dict):
                masked[shown] = self._mask_dict(item, row=row, station=station or self._names.get(key) == "DET")
                continue
            masked[shown] = self._mask(item, key, row=bin_row if _is_number(item) else row)
            if station and _is_number(masked[shown]) and key not in _BIN_NUMBERS:
                masked[shown] = _rounded(masked[shown])
        if withheld:
            masked["withheld_items"] = withheld
        return masked

    def _mask_text(self, text: str, *, is_key: bool = False) -> str:
        if text in self._paths and not is_key:
            return self._token(self._paths[text], "PATH")
        if text in self._names:
            return self._token(text, self._names[text])
        if _SEPARATOR.search(text) and _exists(text):  # the whole value is a path, with or without spaces
            return self._token(str(Path(text).resolve()), "PATH")
        lines = text.splitlines()
        if len(lines) > MAX_ITEMS:
            text = "\n".join([*lines[:MAX_ITEMS], f"[{len(lines) - MAX_ITEMS} lines withheld]"])
        pieces: list[str] = []
        position = 0
        while position < len(text):
            piece, position = self._next_piece(text, position)
            pieces.append(piece)
        masked = "".join(pieces)
        if re.search(r"(?<![^\W_])DET_\d{3}", masked):  # a sentence about a detector gives its numbers like a table does
            masked = re.sub(r"(?<![\w.:\-])\d{3,}(?:\.\d+)?(?![\w:\-])", lambda number: f"{_rounded(float(number[0])):.0f}", masked)
        return masked

    def _next_piece(self, text: str, position: int) -> tuple[str, int]:
        """The masked form of what starts at ``position`` and where the rest starts."""
        if position == 0 or not text[position - 1].isalnum():
            for path in self._long_paths:
                if text.startswith(path, position) and not text[position + len(path):position + len(path) + 1].isalnum():
                    return self._token(self._paths[path], "PATH"), position + len(path)
            if text[position].isalnum():
                word = _WORD.match(text, position)[0]
                name = self._name_at(text, position)
                # ``margin_m`` stays a word when a junction is called ``margin``, and ``2.5`` a number when one is ``2``.
                if name and not (len(name) < len(word) and not re.search(r"\d", word) and word in _vocabulary()
                                 or name.isdecimal() and _DECIMAL.match(text, position)):
                    return self._token(name, self._names[name]), position + len(name)
        match = _SCAN.match(text, position)
        if match is None:
            return text[position], position + 1
        found, kind = match[0], match.lastgroup
        if kind == "path":
            found = found.rstrip(".,:;)]}")
            return self._token(found, "PATH"), position + len(found)
        if kind == "url":
            return self._token(found, "NAME"), match.end()
        if kind in {"pair", "labelled"} or kind == "decimal" and len(found.split(".")[1]) > 4:
            return "[coordinate withheld]", match.end()
        if kind == "word":
            plain = len(found) < 6 if found.isdecimal() else (
                found in _vocabulary()
                or re.fullmatch(r"\d+[a-z]{1,3}|(?:_\d{1,5})+", found))  # 300s, and the lane number after an edge
            if not plain:
                return self._token(found, "NAME"), match.end()
        return found, match.end()

    def _name_at(self, text: str, position: int) -> str | None:
        """The longest name of an input file that starts here and ends at the end of a word."""
        best = None
        for part in _ALNUM.finditer(text, position, position + self._longest + 1):
            if part.end() - position > self._longest:
                break
            if text[position:part.end()] in self._names and not text[part.end():part.end() + 1].isalnum():
                best = text[position:part.end()]
        return best


def from_environment() -> OutputMask:
    try:
        return OutputMask(os.environ[ENVIRONMENT_VARIABLE].strip())
    except (OSError, ValueError):
        raise MaskError(f"{ENVIRONMENT_VARIABLE} does not name a folder that can be used") from None


def filtered_error(mask: OutputMask | None, command: str, error: Exception) -> str:
    """The message of ``error`` for the reader; when it cannot be masked and logged, none of it."""
    if isinstance(error, MaskError):
        return str(error)
    try:
        message = mask.mask_text(str(error))
        mask.log_sent(command, message)
        return message
    except Exception:  # noqa: BLE001 - fail closed.
        return "the command failed and the output mask could not mask its message"


def _is_row(record: dict[Any, Any]) -> bool:
    """Whether a record holds one time bin: its numbers are then a row of the count table."""
    return any(key in _BIN_KEYS for key in record) or record.get("bins") in (0, 1)


def _xml_names(lines: Iterable[str]) -> Iterator[tuple[str, str]]:
    for line in lines:
        for tag, attributes in _XML_NAMES.findall(line):
            for attribute, value in _XML_ATTRIBUTE.findall(attributes):
                value = html.unescape(value)
                if tag != "interval" or value not in _vocabulary():
                    yield value, "NAME" if attribute == "name" else _XML_KINDS.get(tag, "DET")
        for value in _XML_TAG.findall(line):
            yield html.unescape(value), "NAME"


def _csv_names(handle: Any) -> Iterator[tuple[str, str]]:
    header_line = handle.readline()
    delimiter = max(",;\t", key=header_line.count)
    header = next(csv.reader([header_line], delimiter=delimiter), [])
    values: list[set[str]] = [set() for _ in header]
    for record in csv.reader(handle, delimiter=delimiter):
        for column, cell in zip(values, record, strict=False):
            column.add(cell)
    for title, column in zip(header, values, strict=True):
        title = title.strip().lower()
        kind = next((kind for kind, words in _KIND_OF_COLUMN if any(word in title for word in words)), "NAME")
        named = _ID_COLUMN.search(title) is not None
        for cell in column:
            if named:
                yield cell, "NAME" if "name" in title else kind
                if title.endswith("s"):
                    yield from ((part, kind) for part in re.split(r"[;,|\s]+", cell))
            elif not re.fullmatch(r"[\d.,:+\-TZeE\s/]*", cell) and not set(re.findall(r"\w+", cell)) <= _vocabulary():
                yield cell, "NAME"
