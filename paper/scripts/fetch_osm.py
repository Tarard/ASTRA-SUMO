"""Download one dated OpenStreetMap snapshot per study area, once.

Both methods of experiment A read the same file (B0 through osmBuild, B1 through ``source_osm_path``), so the
comparison never depends on two downloads. The snapshot is pinned with Overpass ``[date:...]`` and recorded with
its SHA-256, the endpoint and the query, so that anyone can fetch the same state of the map again.

Usage:
    python paper/scripts/fetch_osm.py --areas paper/areas.json --out outputs/paper/osm [--only ID ...]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from astra_sumo.core.osm_network import Bbox, build_overpass_query

ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
)
USER_AGENT = "ASTRA-SUMO-paper/1.0 (+https://github.com/Tarard/ASTRA-SUMO)"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_bbox(text: str) -> Bbox:
    west, south, east, north = (float(value) for value in text.split(","))
    return Bbox(west=west, south=south, east=east, north=north)


def fetch(query: str, timeout: float) -> tuple[bytes, str]:
    errors = []
    for endpoint in ENDPOINTS:
        for attempt in range(3):
            request = urllib.request.Request(
                endpoint,
                data=urllib.parse.urlencode({"data": query}).encode(),
                headers={"User-Agent": USER_AGENT},
            )
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    body = response.read()
                if b"<osm" not in body[:500]:
                    raise ValueError("response is not OSM XML")
                if b"<remark" in body[-4000:]:
                    raise ValueError("Overpass reported a runtime error or a remark (incomplete result)")
                return body, endpoint
            except (urllib.error.URLError, TimeoutError, ValueError) as error:
                errors.append(f"{endpoint} attempt {attempt + 1}: {error}")
                time.sleep(10 * (attempt + 1))
    raise RuntimeError("all Overpass endpoints failed:\n" + "\n".join(errors))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--areas", type=Path, default=Path("paper/areas.json"))
    parser.add_argument("--out", type=Path, default=Path("outputs/paper/osm"))
    parser.add_argument("--only", nargs="*", default=None, help="area ids to fetch")
    parser.add_argument("--timeout", type=float, default=600.0)
    args = parser.parse_args()

    config = json.loads(args.areas.read_text(encoding="utf-8"))
    snapshot_date = config["osm_snapshot_date"]
    args.out.mkdir(parents=True, exist_ok=True)
    manifest_path = args.out / "osm-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}

    for area in config["areas"]:
        if args.only and area["id"] not in args.only:
            continue
        target = args.out / f"{area['id']}.osm.xml"
        if target.exists():
            print(f"{area['id']}: exists, kept ({sha256(target)[:12]})")
            continue
        query = build_overpass_query(
            parse_bbox(area["bbox"]), timeout=int(args.timeout), historical_date=snapshot_date, include_railway=True
        )
        body, endpoint = fetch(query, args.timeout)
        partial = target.with_suffix(".partial")
        partial.write_bytes(body)
        partial.replace(target)
        manifest[area["id"]] = {
            "file": target.name,
            "sha256": sha256(target),
            "bytes": target.stat().st_size,
            "bbox": area["bbox"],
            "snapshot_date": snapshot_date,
            "endpoint": endpoint,
            "query": query,
            "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"{area['id']}: {target.stat().st_size} bytes from {endpoint}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
