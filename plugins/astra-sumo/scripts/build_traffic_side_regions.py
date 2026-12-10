"""Rebuild the bundled left-hand traffic regions from a Natural Earth Admin 0 countries GeoJSON file.

    python plugins/astra-sumo/scripts/build_traffic_side_regions.py ne_10m_admin_0_countries.geojson
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from astra_sumo.core.traffic_side import LEFT_HAND_COUNTRIES  # noqa: E402
from astra_sumo.core.traffic_side_regions import build_regions  # noqa: E402


def main() -> None:
    features = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["features"]
    target = Path(__file__).resolve().parents[1] / "src/astra_sumo/data/world/traffic_side_regions.wkb.gz"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(build_regions(features, LEFT_HAND_COUNTRIES))
    print(f"{target} {target.stat().st_size} bytes")


if __name__ == "__main__":
    main()
