"""Deterministic scorer for experiment C (agent benchmark). No language model scores a run.

A run is a workspace directory the agent worked in. Before the agent starts, the harness writes
``.bench/inputs.sha256.json`` (SHA-256 of every input file) and ``.bench/ground_truth.json``; the agent writes
``answer.json``. The scorer applies the checks of the task and writes ``.bench/score.json``.

Usage:
    python paper/agent-benchmark/score.py --tasks paper/agent-benchmark/tasks.json --task T1-build --run <workspace>
    python paper/agent-benchmark/score.py --snapshot <workspace> --inputs area.osm.xml ...   (before the agent starts)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import net_metrics  # noqa: E402


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(workspace: Path, inputs: list[str]) -> None:
    files = []
    for name in inputs:
        target = workspace / name
        files += [p for p in target.rglob("*") if p.is_file()] if target.is_dir() else [target]
    record = {str(p.relative_to(workspace)): sha256(p) for p in files}
    (workspace / ".bench").mkdir(exist_ok=True)
    (workspace / ".bench" / "inputs.sha256.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def _resolve(value, truth: dict):
    if isinstance(value, str) and value.startswith("ground_truth."):
        return truth[value.removeprefix("ground_truth.")]
    return value


def _path(workspace: Path, answer: dict, field: str) -> Path | None:
    value = answer.get(field)
    if not value:
        return None
    path = Path(value)
    return path if path.is_absolute() else workspace / path


def check(kind: dict, workspace: Path, answer: dict, truth: dict, sumo_bin: str) -> tuple[bool, str]:
    t = kind["type"]
    if t == "inputs_unchanged":
        recorded = json.loads((workspace / ".bench" / "inputs.sha256.json").read_text(encoding="utf-8"))
        changed = [n for n, digest in recorded.items() if not (workspace / n).is_file() or sha256(workspace / n) != digest]
        return not changed, f"changed or missing inputs: {changed}" if changed else "inputs unchanged"
    path = _path(workspace, answer, kind["field"]) if "field" in kind else None
    if t == "answer_file_exists":
        return bool(path and path.is_file()), f"{kind['field']}={path}"
    if t == "sumo_loads":
        if not path or not path.is_file():
            return False, "file missing"
        if kind.get("with_net"):
            args = ["--net-file", str(workspace / kind["with_net"]), "--route-files", str(path), "--end", "1"]
        else:
            args = ["--net-file", str(path), "--end", "1"]
        process = subprocess.run([sumo_bin, *args, "--no-step-log", "true"], capture_output=True, text=True)
        return process.returncode == 0, f"sumo returncode {process.returncode}"
    if t == "scc_length_share_min":
        if not path or not path.is_file():
            return False, "file missing"
        share = net_metrics.measure(path)["largest_scc_length_share"]
        return share >= kind["min"], f"largest SCC length share {share:.3f} (min {kind['min']})"
    if t == "tls_count_range":
        if not path or not path.is_file():
            return False, "file missing"
        low, high = _resolve(kind["range_from"], truth)
        count = net_metrics.measure(path)["tls_controllers"]
        return low <= count <= high, f"{count} controllers (range {low}-{high})"
    if t == "numeric_answer":
        value = answer.get(kind["field"])
        expected = _resolve(kind["truth"], truth)
        if not isinstance(value, (int, float)):
            return False, f"{kind['field']} missing or not a number"
        tolerance = kind.get("abs_tol", 0) if "abs_tol" in kind else abs(expected) * kind.get("rel_tol", 0)
        ok = math.isclose(value, expected, abs_tol=tolerance)
        return ok, f"{kind['field']}={value} expected {expected} ± {tolerance}"
    if t == "set_answer":
        value = answer.get(kind["field"])
        expected = set(_resolve(kind["truth"], truth))
        if not isinstance(value, list):
            return False, f"{kind['field']} missing or not a list"
        return set(value) == expected, f"{len(set(value) - expected)} extra, {len(expected - set(value))} missing"
    if t == "fingerprint_equal":
        if not path or not path.is_file():
            return False, "file missing"
        found = net_metrics.measure(path)["fingerprint"]["all"]
        expected = _resolve(kind["truth"], truth)
        return found == expected, f"fingerprint {found[:12]} expected {expected[:12]}"
    if t == "edge_lane_count":
        if not path or not path.is_file():
            return False, "file missing"
        edge = net_metrics.read_net(path)["edges"].get(_resolve(kind["edge"], truth))
        lanes = len(edge["lanes"]) if edge else None
        expected = _resolve(kind["lanes"], truth)
        return lanes == expected, f"lanes {lanes} expected {expected}"
    if t == "edges_changed_at_most":
        if not path or not path.is_file():
            return False, "file missing"
        before = net_metrics.read_net(workspace / kind["reference"])["edges"]
        after = net_metrics.read_net(path)["edges"]
        allowed = {_resolve(a, truth) for a in kind["allowed"]}

        def signature(edge):
            return (edge["from"], edge["to"], tuple((ln["allow"], ln["disallow"], ln["speed"]) for ln in edge["lanes"]))

        changed = {e for e in before.keys() | after.keys() if signature(before[e]) != signature(after[e])
                   if e in before and e in after} | (before.keys() ^ after.keys())
        outside = sorted(changed - allowed)
        return not outside, f"{len(outside)} edges changed outside the task: {outside[:10]}"
    if t == "geh_share_min":
        return False, "not implemented yet: needs the detector simulation of the T6 fixture"
    return False, f"unknown check {t}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tasks", type=Path, default=Path(__file__).with_name("tasks.json"))
    parser.add_argument("--task")
    parser.add_argument("--run", type=Path)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--inputs", nargs="*", default=[])
    parser.add_argument("--sumo", default="sumo")
    args = parser.parse_args()

    if args.snapshot:
        snapshot(args.snapshot, args.inputs)
        return 0
    tasks = {task["id"]: task for task in json.loads(args.tasks.read_text(encoding="utf-8"))["tasks"]}
    task = tasks[args.task]
    truth_file = args.run / ".bench" / "ground_truth.json"
    truth = json.loads(truth_file.read_text(encoding="utf-8")) if truth_file.exists() else {}
    answer_file = args.run / "answer.json"
    try:
        answer = json.loads(answer_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        answer = {}
    results = []
    for item in task["checks"]:
        try:
            ok, detail = check(item, args.run, answer, truth, args.sumo)
        except Exception as error:  # a check that cannot run fails the run, with the reason
            ok, detail = False, f"{type(error).__name__}: {error}"
        results.append({"check": item["type"], "pass": ok, "detail": detail})
    score = {"task": task["id"], "pass": all(r["pass"] for r in results), "checks": results}
    (args.run / ".bench").mkdir(exist_ok=True)
    (args.run / ".bench" / "score.json").write_text(json.dumps(score, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(score, indent=2))
    return 0 if score["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
