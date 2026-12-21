"""Signal approaches on aerial photos, turned to the driving direction with a metre grid, to read queues off.

How much road a standing car takes (its length and the gap to the car in front) decides how many cars a short
edge stores. An aerial photo taken while a queue stood at a signal shows it. ``render_queue_strips`` cuts the last
metres of the widest signal approaches of a network out of the imagery, turns each so that traffic drives to the
right, and draws a line every metre. A reader notes the front of each queued vehicle and gets the spacing; that
goes into the evidence of ``astra twin vehicle-type`` with the strips it was read from.

Nothing here looks at pixels: which strips show a queue, and where a vehicle ends, is the reader's judgement.
Most strips show an empty road; services with several photo epochs (``times``) give more chances of a queue.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
from pyproj import Transformer

from ..artifact_io import write_json_atomic
from ..candidate_contracts import file_sha256
from ..reference.reference_spatial_registration import read_network_coordinate_frame
from .aerial_junctions import Fetch, _along, _car, _crop, _download
from .network_aerial_review import _metric_crs

STRIP_SCHEMA = "astra.aerial-queue-strips/v1"
LANE_WIDTH_M = 3.3


def render_queue_strips(*, net_file: str | Path, output_dir: str | Path, imagery: dict[str, Any],
                        edge_ids: list[str] | None = None, times: list[str] | None = None, length_m: float = 60.0,
                        min_car_lanes: int = 2, limit: int = 30, pixels_per_metre: int = 20,
                        fetch: Fetch | None = None) -> dict[str, Any]:
    """Write ``<output_dir>/strips/<n>[_<time>].png`` and ``strips.json``.

    Without ``edge_ids`` the approaches to signals with at least ``min_car_lanes`` car lanes and ``length_m`` of
    length are drawn, widest first, up to ``limit``. ``imagery`` is as for junction views (``wms_url``, ``layer``,
    ``crs``, ``attribution``, ``licence``, optional ``resolution_m``); ``times`` requests each strip once per
    photo epoch of a service with a time dimension. In a strip the edge ends at the right-hand grid line marked 0.
    """
    import sumolib

    net_file, output_dir = Path(net_file).resolve(strict=True), Path(output_dir).resolve()
    if (output_dir / "strips.json").exists():
        raise ValueError("output_dir already holds queue strips")
    if not imagery.get("attribution") or not imagery.get("licence"):
        raise ValueError("imagery needs its attribution and licence")
    if not 20.0 <= float(length_m) <= 150.0 or not 5 <= int(pixels_per_metre) <= 40:
        raise ValueError("length_m is 20 to 150 and pixels_per_metre 5 to 40")
    frame = read_network_coordinate_frame(net_file)
    transformer = Transformer.from_crs(_metric_crs(frame.projection), _metric_crs(imagery["crs"]), always_xy=True,
                                       allow_ballpark=False)

    def project(point: tuple[float, ...]) -> tuple[float, float]:
        return transformer.transform(point[0] - frame.net_offset_x, point[1] - frame.net_offset_y, errcheck=True)

    net = sumolib.net.readNet(str(net_file), withInternal=False)
    if edge_ids:
        edges = [net.getEdge(edge_id) for edge_id in edge_ids]
    else:
        edges = [edge for edge in net.getEdges()
                 if edge.getToNode().getType().startswith("traffic_light") and edge.getLength() >= length_m
                 and sum(map(_car, edge.getLanes())) >= min_car_lanes]
        edges.sort(key=lambda edge: (-sum(map(_car, edge.getLanes())), edge.getID()))
        edges = edges[:limit]
    if not edges:
        raise ValueError("no signal approach to draw")
    folder = output_dir / "strips"
    folder.mkdir(parents=True, exist_ok=True)
    scale = int(pixels_per_metre)
    strips = []
    for number, edge in enumerate(edges, 1):
        shape = [point[:2] for point in edge.getShape()]
        back = list(reversed(shape))
        end, start = project(back[0]), project(_along(back, float(length_m)))
        angle = math.atan2(end[1] - start[1], end[0] - start[0])
        centre = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
        half = float(length_m) / 2 + 12.0
        side = int(2 * half * scale)
        width = len(edge.getLanes()) * LANE_WIDTH_M + 4.0
        for time in times or [None]:
            source = {**imagery, "time": time} if time else imagery
            photo, url = _crop(source, (centre[0] - half, centre[1] - half, centre[0] + half, centre[1] + half),
                               (side, side), fetch or _download)
            photo = photo if photo.size == (side, side) else photo.resize((side, side), Image.Resampling.BICUBIC)
            # Image rows run south; turning by minus the heading puts the driving direction on the +x axis.
            turned = photo.rotate(-math.degrees(angle), resample=Image.Resampling.BICUBIC)
            w, h = int(float(length_m) * scale), int(width * scale)
            strip = turned.crop((side // 2 - w // 2, side // 2 - h // 2, side // 2 + w // 2, side // 2 + h // 2))
            sheet = Image.new("RGB", (w, h + 16), "white")
            sheet.paste(strip, (0, 16))
            draw = ImageDraw.Draw(sheet, "RGBA")
            for metre in range(int(length_m) + 1):
                x = min(w - 1, w - metre * scale)
                draw.line((x, 16, x, h + 16), fill=(255, 255, 0, 150 if metre % 5 == 0 else 60))
                if metre % 5 == 0:
                    draw.text((max(0, x - 14), 2), str(metre), fill=(0, 0, 0, 255))
            name = f"{number:03d}" + (f"_{time}" if time else "") + ".png"
            sheet.save(folder / name)
            strips.append({"strip": name, "edge_id": edge.getID(), "car_lanes": sum(map(_car, edge.getLanes())),
                           "time": time, "imagery_source": url})
    report = {"schema": STRIP_SCHEMA, "status": "measured", "net_file": str(net_file),
              "net_sha256": file_sha256(net_file), "imagery": dict(imagery), "length_m": length_m,
              "pixels_per_metre": scale, "imagery_resolution_m": imagery.get("resolution_m"), "strips": strips,
              "reading": "Traffic drives to the right; the numbers are metres before the end of the edge; a line "
                         "every metre. Note the front of each vehicle of a queue; the differences are the queue "
                         "spacing. One photo cannot show whether the vehicles stand.",
              "strips_file": str(output_dir / "strips.json")}
    write_json_atomic(output_dir / "strips.json", report)
    return report
