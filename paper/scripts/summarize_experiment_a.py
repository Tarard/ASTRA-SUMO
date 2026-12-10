"""Turn the result files of experiment A into the paper's table and figure.

Reads ``<out>/<area>/<method>/run-*/result.json`` and writes, next to them:
- ``runs.csv``: one row per run (long format, every measured value)
- ``table-a.csv`` and ``table-a.tex``: one row per area and method (median over runs, and run-to-run spread)
- ``fig-a.pdf``/``.png``: routed OD share and controllers per area, B0 vs B1 (needs matplotlib, extra ``reports``)

Run-to-run reproducibility per area and method:
- ``distinct_files``: distinct SHA-256 of the network files (a header with paths or dates makes these differ)
- ``distinct_content``: distinct canonical fingerprints (edges, connections, signal programs, junctions)
- ``max_tls_diff``: the largest number of traffic-light controllers that differ from run 1 (added, removed or
  changed program)
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import net_metrics  # noqa: E402

ROW_FIELDS = (
    "area", "method", "repeat", "returncode", "crashed", "wall_seconds", "open_gate_count",
    "passenger_edges", "passenger_lane_km", "junctions", "signalised_junctions", "tls_controllers",
    "largest_scc_length_share", "od_mapped_share", "od_connected_share",
    "routed_share", "completion_share", "teleports", "net_sha256", "fingerprint",
    "astra_status", "variant_tls_controllers", "variant_routed_od_graph_share",
)


def load_runs(out: Path) -> list[dict]:
    rows = []
    for result_file in sorted(out.glob("*/*/run-*/result.json")):
        result = json.loads(result_file.read_text(encoding="utf-8"))
        metrics = result.get("metrics", {})
        simulation = result.get("simulation", {})
        row = {
            "area": result["area"],
            "method": result["method"],
            "repeat": result["repeat"],
            "returncode": result["returncode"],
            "crashed": result["crashed"],
            "wall_seconds": result["wall_seconds"],
            "open_gate_count": result.get("open_gate_count", ""),
            **{key: metrics.get(key, "") for key in ROW_FIELDS if key in metrics},
            "routed_share": simulation.get("routed_share", ""),
            "completion_share": simulation.get("completion_share", ""),
            "teleports": simulation.get("teleports", ""),
            "fingerprint": metrics.get("fingerprint", {}).get("all", ""),
            "astra_status": result.get("astra_status", ""),
            "variant_tls_controllers": result.get("tls_variant_metrics", {}).get("tls_controllers", ""),
            "variant_routed_od_graph_share": result.get("tls_variant_metrics", {}).get("od_connected_share", ""),
            "_net": str(result_file.parent / "network.net.xml"),
        }
        rows.append(row)
    return rows


def _median(values):
    numbers = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return statistics.median(numbers) if numbers else None


def summarize(rows: list[dict]) -> list[dict]:
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in rows:
        groups[(row["area"], row["method"])].append(row)
    table = []
    for (area, method), runs in sorted(groups.items()):
        runs.sort(key=lambda r: r["repeat"])
        built = [r for r in runs if r["net_sha256"]]
        tls_diffs = []
        if built:
            first = Path(built[0]["_net"])
            for other in built[1:]:
                diff = net_metrics.tls_difference(first, Path(other["_net"]))
                tls_diffs.append(diff["tls_only_in_a"] + diff["tls_only_in_b"] + diff["tls_program_changed"])
        table.append(
            {
                "area": area,
                "method": method,
                "runs": len(runs),
                "crashes": sum(1 for r in runs if r["crashed"]),
                "status": "/".join(sorted({str(r["astra_status"]) for r in runs if r["astra_status"]})) or "--",
                "distinct_files": len({r["net_sha256"] for r in built}),
                "distinct_content": len({r["fingerprint"] for r in built}),
                "max_tls_diff": max(tls_diffs, default=0),
                "wall_seconds": _median([r["wall_seconds"] for r in runs]),
                "open_gates": _median([r["open_gate_count"] for r in runs]),
                "lane_km": _median([r["passenger_lane_km"] for r in built]),
                "tls_controllers": _median([r["tls_controllers"] for r in built]),
                "variant_tls_controllers": _median([r["variant_tls_controllers"] for r in built]),
                "scc_length_share": _median([r["largest_scc_length_share"] for r in built]),
                "routed_share": _median([r["routed_share"] for r in built]),
                "teleports": _median([r["teleports"] for r in built]),
            }
        )
    return table


def write_csv(path: Path, rows: list[dict], fields) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fields), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _fmt(value, digits=2):
    if value is None or value == "":
        return "--"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def write_tex(path: Path, table: list[dict]) -> None:
    lines = [
        r"\begin{tabular}{llrrrrrrrr}",
        r"\toprule",
        r"Area & Method & Runs & Crashes & Distinct nets & Max TLS diff & Time (s) & Open gates & "
        r"Controllers & Routed OD \\",
        r"\midrule",
    ]
    for row in table:
        lines.append(
            " & ".join(
                [
                    row["area"], row["method"].upper(), _fmt(row["runs"]), _fmt(row["crashes"]),
                    _fmt(row["distinct_content"]), _fmt(row["max_tls_diff"]), _fmt(row["wall_seconds"], 1),
                    _fmt(row["open_gates"], 0), _fmt(row["tls_controllers"], 0), _fmt(row["routed_share"]),
                ]
            )
            + r" \\"
        )
    lines += [r"\bottomrule", r"\end{tabular}", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def write_figure(out: Path, table: list[dict]) -> None:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib not installed (extra 'reports'); figure skipped", file=sys.stderr)
        return
    areas = sorted({row["area"] for row in table})
    by_key = {(row["area"], row["method"]): row for row in table}
    fig, axes = plt.subplots(1, 2, figsize=(10, 0.45 * len(areas) + 1.5), sharey=True)
    for axis, key, label in (
        (axes[0], "routed_share", "Routed share of common OD pairs"),
        (axes[1], "tls_controllers", "Traffic-light controllers"),
    ):
        for offset, method, colour in ((-0.2, "b0", "#8c8c8c"), (0.2, "b1", "#2a6fbb")):
            values = [by_key.get((area, method), {}).get(key) or 0 for area in areas]
            axis.barh([i + offset for i in range(len(areas))], values, height=0.4, color=colour,
                      label="B0 netconvert" if method == "b0" else "B1 ASTRA")
        axis.set_xlabel(label)
    axes[0].set_yticks(range(len(areas)), areas)
    axes[0].legend(loc="lower right", frameon=False)
    fig.tight_layout()
    for suffix in ("pdf", "png"):
        fig.savefig(out / f"fig-a.{suffix}", dpi=200)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path("outputs/paper/exp-a"))
    args = parser.parse_args()
    rows = load_runs(args.out)
    if not rows:
        print(f"no result.json under {args.out}", file=sys.stderr)
        return 3
    table = summarize(rows)
    write_csv(args.out / "runs.csv", rows, ROW_FIELDS)
    write_csv(args.out / "table-a.csv", table, table[0].keys())
    write_tex(args.out / "table-a.tex", table)
    write_figure(args.out, table)
    print(json.dumps(table, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
