from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path



@dataclass(frozen=True)
class NetworkCoordinateFrame:
    net_offset_x: float
    net_offset_y: float
    projection: str

    def local_to_projected(self, point: tuple[float, float]) -> tuple[float, float]:
        return (point[0] - self.net_offset_x, point[1] - self.net_offset_y)

    def projected_to_local(self, point: tuple[float, float]) -> tuple[float, float]:
        return (point[0] + self.net_offset_x, point[1] + self.net_offset_y)


def read_network_coordinate_frame(path: str | Path) -> NetworkCoordinateFrame:
    frame, _junctions = _read_network(Path(path).expanduser().resolve(strict=True))
    return frame


def _read_network(path: Path) -> tuple[NetworkCoordinateFrame, dict[str, tuple[float, float]]]:
    root = ET.parse(path).getroot()
    location = root.find("location")
    if location is None:
        raise ValueError(f"SUMO network has no location metadata: {path}")
    offset_text = location.get("netOffset", "")
    projection = location.get("projParameter", "").strip()
    try:
        offset_x, offset_y = (float(value) for value in offset_text.split(","))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"SUMO network has an invalid netOffset: {path}") from exc
    if not projection or projection == "!":
        raise ValueError(f"SUMO network has no usable projected CRS: {path}")
    junctions: dict[str, tuple[float, float]] = {}
    for junction in root.findall("junction"):
        junction_id = junction.get("id", "")
        try:
            point = (float(junction.get("x", "")), float(junction.get("y", "")))
        except ValueError:
            continue
        if junction_id:
            junctions[junction_id] = point
    return NetworkCoordinateFrame(offset_x, offset_y, projection), junctions
