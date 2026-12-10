"""Experiment A/B: build every study area with B0 (plain netconvert, osmWebWizard defaults) and B1 (astra build),
several times each, from the same dated OSM file, and measure each network.

B0 calls SUMO's own osmBuild.py with the options osmWebWizard uses for a car-only network without public
transport: DEFAULT_NETCONVERT_OPTS + --tls.default-type actuated (+ --lefthand), the osmNetconvert typemap and
--keep-edges.by-vclass passenger. B1 calls ``astra build`` with the standard profile and ``source_osm_path``.

Both methods run the SUMO programs of the pinned ``eclipse-sumo`` package (SUMO_HOME is set to it).
The run is resumable: a run directory with a ``result.json`` is skipped.

Usage:
    python paper/scripts/run_experiment_a.py --areas paper/areas.json --osm-dir outputs/paper/osm \
        --out outputs/paper/exp-a --repeats 5 [--only ID ...] [--methods b0 b1] [--simulate]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import sumo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import net_metrics  # noqa: E402
import simulate  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
SUMO_HOME = Path(sumo.SUMO_HOME)
OSMBUILD = SUMO_HOME / "tools" / "osmBuild.py"
TYPEMAP = SUMO_HOME / "data" / "typemap" / "osmNetconvert.typ.xml"


def pinned_env() -> dict[str, str]:
    env = dict(os.environ)
    env["SUMO_HOME"] = str(SUMO_HOME)
    env["PATH"] = os.pathsep.join([str(SUMO_HOME / "bin"), str(Path(sys.executable).parent), env.get("PATH", "")])
    env["PYTHONPATH"] = os.pathsep.join([str(REPO / "plugins" / "astra-sumo" / "src"), env.get("PYTHONPATH", "")])
    return env


def b0_netconvert_options(area: dict) -> str:
    sys.path.insert(0, str(SUMO_HOME / "tools"))
    import osmBuild  # noqa: PLC0415  (SUMO's own module, pinned version)

    options = " " + osmBuild.DEFAULT_NETCONVERT_OPTS + ",--tls.default-type,actuated"
    if area["traffic_side"] == "left":
        options += ",--lefthand"
    return options


def run_b0(area: dict, osm_file: Path, run_dir: Path) -> dict:
    command = [
        sys.executable, str(OSMBUILD),
        "--osm-file", str(osm_file.resolve()),
        "--prefix", "b0",
        "--output-directory", str(run_dir.resolve()),
        "--vehicle-classes", "passenger",
        "--netconvert-typemap", str(TYPEMAP),
        "--netconvert-options", b0_netconvert_options(area),
    ]
    started = time.perf_counter()
    process = subprocess.run(command, cwd=run_dir, env=pinned_env(), capture_output=True, text=True)
    wall = time.perf_counter() - started
    (run_dir / "stdout.txt").write_text(process.stdout, encoding="utf-8")
    (run_dir / "stderr.txt").write_text(process.stderr, encoding="utf-8")
    net_file = run_dir / "b0.net.xml"
    return {
        "command": command,
        "returncode": process.returncode,
        "wall_seconds": round(wall, 2),
        "net_file": str(net_file) if net_file.is_file() else None,
        # osmBuild ignores the netconvert exit code, so a crash shows as a missing or empty network
        "crashed": not net_file.is_file() or net_file.stat().st_size == 0,
    }


def run_b1(area: dict, osm_file: Path, run_dir: Path) -> dict:
    build_dir = run_dir / "build"
    request = {
        "output_dir": str(build_dir.resolve()),
        "bbox": area["bbox"],
        "profile": "standard",
        "traffic_layers": "passenger",
        "source_osm_path": str(osm_file.resolve()),
        "traffic_side": area["traffic_side"],
    }
    request_file = run_dir / "request.json"
    request_file.write_text(json.dumps(request, indent=2) + "\n", encoding="utf-8")
    command = [str(Path(sys.executable).parent / "astra"), "build", str(request_file.resolve()), "--json"]
    started = time.perf_counter()
    process = subprocess.run(command, cwd=REPO, env=pinned_env(), capture_output=True, text=True)
    wall = time.perf_counter() - started
    (run_dir / "stdout.json").write_text(process.stdout, encoding="utf-8")
    (run_dir / "stderr.txt").write_text(process.stderr, encoding="utf-8")
    try:
        payload = json.loads(process.stdout)
    except json.JSONDecodeError:
        payload = {}
    net_file = payload.get("net_file")
    gates = payload.get("gate_status", {})
    open_gates = payload.get("review_required_gates", [])
    return {
        "command": command,
        "request": request,
        "returncode": process.returncode,
        "wall_seconds": round(wall, 2),
        "net_file": net_file if net_file and Path(net_file).is_file() else None,
        # exit code 3 with a network is a build that ended blocked/fail (see astra_status), not a crash
        "crashed": not (net_file and Path(net_file).is_file()),
        "astra_status": payload.get("status"),
        "gate_status": gates,
        "review_required_gates": open_gates,
        "open_gate_count": len(open_gates),
        "build_error": (payload.get("build") or {}).get("error"),
    }


def environment_record(osm_dir: Path) -> dict:
    def output(command: list[str]) -> str:
        try:
            return subprocess.run(command, capture_output=True, text=True, env=pinned_env()).stdout.strip()
        except OSError as error:
            return f"error: {error}"

    manifest = osm_dir / "osm-manifest.json"
    return {
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "platform": platform.platform(),
        "python": sys.version,
        "astra_git_commit": output(["git", "-C", str(REPO), "rev-parse", "HEAD"]),
        "astra_git_dirty": bool(output(["git", "-C", str(REPO), "status", "--porcelain", "--", "plugins"])),
        "sumo_home": str(SUMO_HOME),
        "netconvert_version": output([str(SUMO_HOME / "bin" / "netconvert"), "--version"]).splitlines()[0],
        "sumo_version": output([str(SUMO_HOME / "bin" / "sumo"), "--version"]).splitlines()[0],
        "osm_manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest() if manifest.exists() else None,
        "uv_lock_sha256": hashlib.sha256((REPO / "uv.lock").read_bytes()).hexdigest(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--areas", type=Path, default=Path("paper/areas.json"))
    parser.add_argument("--osm-dir", type=Path, default=Path("outputs/paper/osm"))
    parser.add_argument("--out", type=Path, default=Path("outputs/paper/exp-a"))
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--methods", nargs="+", default=["b0", "b1"], choices=["b0", "b1"])
    parser.add_argument("--only", nargs="*", default=None)
    parser.add_argument("--od-pairs", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--simulate", action="store_true", help="also run the seeded common-OD SUMO simulation")
    parser.add_argument("--keep-build", action="store_true", help="keep B1 build directories (large)")
    args = parser.parse_args()

    config = json.loads(args.areas.read_text(encoding="utf-8"))
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "environment.json").write_text(
        json.dumps(environment_record(args.osm_dir), indent=2) + "\n", encoding="utf-8"
    )

    for area in config["areas"]:
        if args.only and area["id"] not in args.only:
            continue
        osm_file = args.osm_dir / f"{area['id']}.osm.xml"
        if not osm_file.is_file():
            print(f"{area['id']}: no OSM file, run fetch_osm.py first", file=sys.stderr)
            continue
        for repeat in range(1, args.repeats + 1):
            for method in args.methods:
                run_dir = args.out / area["id"] / method / f"run-{repeat}"
                result_file = run_dir / "result.json"
                if result_file.exists():
                    continue
                if run_dir.exists():
                    shutil.rmtree(run_dir)
                run_dir.mkdir(parents=True)
                runner = run_b0 if method == "b0" else run_b1
                result = {"area": area["id"], "method": method, "repeat": repeat, **runner(area, osm_file, run_dir)}
                if result["net_file"]:
                    net_copy = run_dir / "network.net.xml"
                    shutil.copyfile(result["net_file"], net_copy)
                    result["metrics"] = net_metrics.measure(
                        net_copy, area["bbox"], od_count=args.od_pairs, od_seed=args.seed
                    )
                    if args.simulate:
                        result["simulation"] = simulate.run(
                            net_copy, result["metrics"]["_snapped_pairs"], run_dir / "sim", seed=args.seed,
                            env=pinned_env(),
                        )
                    result["metrics"].pop("_snapped_pairs", None)
                variant = run_dir / "build" / "tls_aggregation" / "tls_aggregated.net.xml"
                if method == "b1" and variant.is_file():
                    # the joined-signal network ASTRA writes for review, next to the network it hands off
                    result["tls_variant_metrics"] = net_metrics.measure(
                        variant, area["bbox"], od_count=args.od_pairs, od_seed=args.seed
                    )
                    result["tls_variant_metrics"].pop("_snapped_pairs", None)
                if method == "b1" and not args.keep_build:
                    for heavy in (run_dir / "build").glob("**/*.net.xml"):
                        heavy.unlink()
                result_file.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
                print(
                    f"{area['id']} {method} run {repeat}: rc={result['returncode']} "
                    f"{result['wall_seconds']}s net={'yes' if result['net_file'] else 'no'}",
                    flush=True,
                )
    return 0


if __name__ == "__main__":
    sys.exit(main())
