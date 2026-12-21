"""netconvert's plain XML as the source of a network: read it, edit it, compile it.

A ``.net.xml`` is compiled output. Junction shapes, internal lanes, right-of-way matrices and signal link indices in
it depend on each other, and only netconvert computes them. The plain files it writes with
``--plain-output-prefix`` (nodes, edges, connections, signal programs, types) hold no derived data: an edit there is
exactly what the next compile builds. Measured on central Dresden: removing one connection row changed that
connection, the internal lanes and the right-of-way matrix of its junction and nothing else among 66,174 edges and
893 signal programs.

Two things differ between a net imported from OSM and the same net compiled from its plain files:

- The plain export leaves out lane widths set per lane. Pass the edge file that set them again (``edge_patches``).
- netconvert makes every crossing at a signalised node prioritized when it loads one from a connection file, and
  warns about it. The OSM import leaves them unprioritized, so turning vehicles do not give way to pedestrians.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
from typing import Any, Callable, Iterable
from xml.sax.saxutils import unescape as _xml_unescape

from .candidate_contracts import file_sha256
from .command_runner import run_command

PLAIN_KINDS = {"nodes": ".nod.xml", "edges": ".edg.xml", "connections": ".con.xml", "signals": ".tll.xml",
               "types": ".typ.xml"}
_CONNECTION_ROW = re.compile(r'^\s*<connection\s[^>]*/>\s*$')
_ATTRIBUTE = re.compile(r"""(\w+)=(?:"([^"]*)"|'([^']*)')""")


def plain_files(prefix: str | Path) -> dict[str, Path]:
    """The plain files of a prefix (the value of --plain-output-prefix), by kind. The type file may be missing."""
    prefix = Path(prefix)
    found = {kind: prefix.with_name(prefix.name + suffix) for kind, suffix in PLAIN_KINDS.items()}
    missing = [str(path) for kind, path in found.items() if kind != "types" and not path.is_file()]
    if missing:
        raise FileNotFoundError("Plain files are missing: " + ", ".join(missing))
    return {kind: path for kind, path in found.items() if path.is_file()}


def _open_to_passenger(attributes: dict[str, str]) -> bool:
    """Whether a connection row leaves the turn open to passenger cars as far as the row itself says."""
    if "allow" in attributes:
        return bool({"passenger", "all"} & set(attributes["allow"].split()))
    return not {"passenger", "all"} & set(attributes.get("disallow", "").split())


def remove_passenger_turns(connection_file: str | Path, output_file: str | Path,
                           turns: Iterable[tuple[str, str]]) -> dict[str, Any]:
    """Copy a plain connection file without the rows that let passenger cars take the named turns.

    ``turns`` are (from edge, to edge) pairs. A row of such a turn that only other classes may use (``allow``
    without passenger, or ``disallow`` with it) stays. Every other line is copied byte for byte, so the files
    differ only by the removed rows. The input is not changed; ``output_file`` must be another path.
    """
    source, target = Path(connection_file).resolve(strict=True), Path(output_file).resolve()
    if source == target:
        raise ValueError("Write the edited connection file to a new path.")
    wanted = set(turns)
    removed: Counter[tuple[str, str]] = Counter()
    kept_for_other_classes: Counter[tuple[str, str]] = Counter()
    target.parent.mkdir(parents=True, exist_ok=True)
    with source.open("r", encoding="utf-8", newline="") as reader, target.open("w", encoding="utf-8", newline="") as writer:
        for line in reader:
            if _CONNECTION_ROW.match(line):
                attributes = {k: _xml_unescape(dq if dq != "" or sq == "" else sq) for k, dq, sq in _ATTRIBUTE.findall(line)}
                turn = (attributes.get("from", ""), attributes.get("to", ""))
                if turn in wanted:
                    if _open_to_passenger(attributes):
                        removed[turn] += 1
                        continue
                    kept_for_other_classes[turn] += 1
            writer.write(line)
    return {"source": {"path": str(source), "sha256": file_sha256(source)},
            "output": {"path": str(target), "sha256": file_sha256(target)},
            "removed_row_count": sum(removed.values()),
            "removed_turns": [{"from": start, "to": end, "rows": count} for (start, end), count in sorted(removed.items())],
            "kept_rows_for_other_classes": sum(kept_for_other_classes.values()),
            "turns_without_a_row": [{"from": start, "to": end} for start, end in sorted(wanted - set(removed))]}


def compile_command(netconvert: str, plain: dict[str, Path], net_file: str | Path, *,
                    edge_patches: Iterable[str | Path] = (), node_patches: Iterable[str | Path] = (),
                    options: Iterable[str] = ()) -> list[str]:
    """The netconvert call that compiles plain files into ``net_file``; ``options`` are the output and junction
    options of the import that wrote them (precision, internal link detail, walking areas and the like).
    ``node_patches`` are node files that change attributes of nodes the plain node file holds."""
    edges = ",".join(str(path) for path in (plain["edges"], *edge_patches))
    nodes = ",".join(str(path) for path in (plain["nodes"], *node_patches))
    command = [netconvert, "--node-files", nodes, "--edge-files", edges,
               "--connection-files", str(plain["connections"])]
    # Without the signal file netconvert makes the programs for the connections it is given. That is the way to
    # compile after connections changed: the exported programs name link indices that no longer fit.
    if "signals" in plain:
        command += ["--tllogic-files", str(plain["signals"])]
    if "types" in plain:
        command += ["--type-files", str(plain["types"])]
    return [*command, *options, "--output-file", str(net_file)]


def compile_plain(*, netconvert: str, plain: dict[str, Path], net_file: str | Path,
                  edge_patches: Iterable[str | Path] = (), node_patches: Iterable[str | Path] = (),
                  options: Iterable[str] = (), cwd: Path | None = None,
                  timeout_seconds: float = 600.0, command_runner: Callable[..., Any] = run_command) -> dict[str, Any]:
    """Compile plain files and report the command, its result and the hashes of the inputs and of the net."""
    net_path = Path(net_file)
    edge_patches, node_patches = list(edge_patches), list(node_patches)
    if any(net_path.resolve() == Path(path).resolve() for path in (*plain.values(), *edge_patches, *node_patches)):
        raise ValueError("The net file must not be one of the plain files.")
    command = compile_command(netconvert, plain, net_path, edge_patches=edge_patches, node_patches=node_patches,
                              options=options)
    done = command_runner(command, cwd=cwd, timeout_seconds=timeout_seconds)
    done = done.to_dict() if hasattr(done, "to_dict") else dict(done)
    passed = done.get("returncode") == 0 and net_path.is_file()
    return {"status": "pass" if passed else "blocked", "reason": None if passed else "netconvert_did_not_write_the_net",
            "command": command, "returncode": done.get("returncode"),
            "stderr_tail": str(done.get("stderr") or done.get("error") or "")[-800:],
            "inputs": {**{kind: {"path": str(path), "sha256": file_sha256(path)} for kind, path in plain.items()},
                       "edge_patches": [{"path": str(path), "sha256": file_sha256(Path(path))} for path in edge_patches],
                       **({"node_patches": [{"path": str(path), "sha256": file_sha256(Path(path))}
                                            for path in node_patches]} if node_patches else {})},
            "net_file": {"path": str(net_path), "sha256": file_sha256(net_path)} if passed else None}
