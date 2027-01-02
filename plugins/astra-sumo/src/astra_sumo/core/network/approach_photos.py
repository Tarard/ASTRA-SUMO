"""Approach by approach: aerial photos of the last metres before every light, turned so that the cars drive upwards, to count lanes on.

How many lanes an approach has comes from the map. Where the map is silent or wrong, no rule can find out: the number that is missing looks
like any other number. A look at the road can. ``render_approach_photos`` cuts every approach to a light of a built network out of the imagery,
in two pictures: the last metres before the stop line, large enough to see the lines and arrows, and the road behind them, to see where a lane
begins. Several photos of the same place (other years, or taken in summer) stand side by side: a lorry or a shadow hides a line in one of them.

The reader must not know what the network has, or the reading is no evidence. So what the network says of an approach goes into a file of its
own, ``network.json``; the pictures and ``approaches.json`` say nothing of it. A row of red dots runs up the middle of the road that is asked
for; blue dots mark the other roads of the network that run beside it, whose lanes are asked for in pictures of their own.

Nothing here looks at pixels beyond lifting the shadows. What a photo shows is the reader's judgement (``lane_readings``).
"""
from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import shapely
from PIL import Image, ImageDraw, ImageFont
from pyproj import Transformer

from ..artifact_io import write_json_atomic
from ..candidate_contracts import file_sha256
from ..reference.reference_spatial_registration import read_network_coordinate_frame
from .aerial_junctions import Fetch, _along, _car, _crop, _download, _heading
from .network_aerial_review import _metric_crs

PHOTO_SCHEMA, NETWORK_SCHEMA = "astra.approach-photos/v1", "astra.approach-network/v1"
WIDTH_M, AHEAD_M, NEAR_M, FAR_M = 34.0, 16.0, 40.0, 120.0
_NEAR_PX, _FAR_PX = 22, 12  # pixels per metre
_HALF_M = math.ceil(math.hypot(WIDTH_M / 2, FAR_M)) + 2.0  # of the square that is fetched
_SAME_WAY_DEG, _BESIDE_M = 40.0, 16.0
_DOT_EVERY_M = 10.0
Point = tuple[float, float]


def render_approach_photos(*, net_file: str | Path, output_dir: str | Path, imagery: dict[str, Any] | list[dict[str, Any]],
                           edge_ids: list[str] | None = None, bbox: list[float] | None = None, limit: int | None = None,
                           fetch: Fetch | None = None) -> dict[str, Any]:
    """Write ``<output_dir>/photos/<n>.jpg`` and ``<n>-back.jpg`` per approach, ``approaches.json`` for the reader and ``network.json``.

    Without ``edge_ids`` every road for cars that ends at a light is drawn; ``bbox`` (west, south, east, north in degrees) keeps those that end
    inside. ``imagery`` is as for junction views, or a list of them with the newest photo first; each needs its ``attribution`` and ``licence``.
    """
    import sumolib

    net_file, output_dir = Path(net_file).resolve(strict=True), Path(output_dir).resolve()
    if (output_dir / "approaches.json").exists():
        raise ValueError("output_dir already holds approach photos")
    sources = [imagery] if isinstance(imagery, dict) else list(imagery)
    if not sources or not all(source.get("attribution") and source.get("licence") for source in sources):
        raise ValueError("imagery needs its attribution and licence")
    frame = read_network_coordinate_frame(net_file)
    metric = _metric_crs(frame.projection)
    onto = [Transformer.from_crs(metric, _metric_crs(source["crs"]), always_xy=True, allow_ballpark=False) for source in sources]
    degrees = Transformer.from_crs(metric, 4326, always_xy=True)
    net = sumolib.net.readNet(str(net_file), withInternal=False)
    edges = [net.getEdge(edge_id) for edge_id in edge_ids] if edge_ids else signal_approaches(net)
    if bbox:
        west, south, east, north = bbox
        ends = {edge.getID(): degrees.transform(*_raw(frame, edge.getShape()[-1])) for edge in edges}
        edges = [edge for edge in edges if west <= ends[edge.getID()][0] <= east and south <= ends[edge.getID()][1] <= north]
    edges = edges[:limit] if limit else edges
    if not edges:
        raise ValueError("no approach to draw")
    folder = output_dir / "photos"
    folder.mkdir(parents=True, exist_ok=True)
    lines = [(_line(_stretch(edge)), [_line(_stretch(other)) for other in _beside(edge, net)]) for edge in edges]

    def draw(number: int) -> None:
        """The two pictures of one approach, each with all photos side by side."""
        axis, others = lines[number - 1]
        seen = []
        for source, transformer in zip(sources, onto):
            here, beside = [transformer.transform(*_raw(frame, point)) for point in axis], [
                [transformer.transform(*_raw(frame, point)) for point in other] for other in others]
            seen.append((source, here, beside, _ground(source, here[0], fetch or _download)))
        for suffix, behind, scale in (("", NEAR_M, _NEAR_PX), ("-back", FAR_M, _FAR_PX)):
            panels = [_panel(source, here, beside, ground, behind, scale) for source, here, beside, ground in seen]
            sheet = Image.new("RGB", (sum(panel.width for panel in panels) + 8 * (len(panels) - 1), panels[0].height), "white")
            for index, panel in enumerate(panels):
                sheet.paste(panel, (index * (panel.width + 8), 0))
            sheet.save(folder / f"{number:04d}{suffix}.jpg", quality=90)

    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(draw, range(1, len(edges) + 1)))
    rows = [{"approach": f"{number:04d}", "near": f"photos/{number:04d}.jpg", "back": f"photos/{number:04d}-back.jpg", "roads_beside": len(others)}
            for number, (_axis, others) in enumerate(lines, 1)]
    photos = [dict(source) for source in sources]
    write_json_atomic(output_dir / "network.json", {"schema": NETWORK_SCHEMA, "net_file": str(net_file), "net_sha256": file_sha256(net_file),
                                                    "approaches": what_the_network_has(edges, net, frame)})
    report = {"schema": PHOTO_SCHEMA, "status": "measured", "imagery": photos, "approaches": rows,
              "scale": {"near_px_per_m": _NEAR_PX, "back_px_per_m": _FAR_PX, "width_m": WIDTH_M, "ahead_m": AHEAD_M, "near_m": NEAR_M, "back_m": FAR_M},
              "marks": "Cars of the approach drive upwards. Red triangles at both sides: the stop line of the network, which may be off by some "
                       "metres. Red dots every 10 m: the middle of the road that is asked for. Blue dots: other roads beside it. The numbers at the "
                       "left side are metres before the triangles.",
              "approaches_file": str(output_dir / "approaches.json"), "network_file": str(output_dir / "network.json")}
    write_json_atomic(output_dir / "approaches.json", report)
    return report


def signal_approaches(net: Any) -> list[Any]:
    """The roads for cars that end at a light, by the junction and then by their direction."""
    found = [edge for edge in net.getEdges() if edge.getToNode().getType().startswith("traffic_light") and any(map(_car, edge.getLanes()))]
    return sorted(found, key=lambda edge: (edge.getToNode().getID(), _heading(edge.getShape()[-2][:2], edge.getShape()[-1][:2]), edge.getID()))


def what_the_network_has(edges: list[Any], net: Any, frame: Any) -> list[dict[str, Any]]:
    """A row for every approach: the road, its lanes, where it ends and in which direction, and the ways of the map under it from the stop line back."""
    degrees = Transformer.from_crs(_metric_crs(frame.projection), 4326, always_xy=True)
    table = []
    for number, edge in enumerate(edges, 1):
        (lon, lat), line, lanes = degrees.transform(*_raw(frame, edge.getShape()[-1])), _middle(edge), edge.getLanes()
        ways = [way for road in _stretch(edge) for lane in road.getLanes() for way in reversed((lane.getParam("origId") or "").split())]
        table.append({"approach": f"{number:04d}", "edge_id": edge.getID(), "junction_id": edge.getToNode().getID(), "name": edge.getName() or "",
                      "lon": round(lon, 7), "lat": round(lat, 7), "heading_deg": _heading(_along(line, 15.0), line[0]), "length_m": round(edge.getLength(), 1),
                      "car_lanes": sum(map(_car, lanes)), "bus_lanes": sum(not _car(lane) and lane.allows("bus") for lane in lanes),
                      # Where each lane for cars leads, from the left: SUMO's letters s, l, L, r, R and t.
                      "leads": ["".join(sorted({link.getDirection() for link in lane.getOutgoing() if _car(link.getToLane())})) for lane in reversed(lanes) if _car(lane)],
                      "ways": list(dict.fromkeys(ways)), "roads_beside": {other.getID(): sum(map(_car, other.getLanes())) for other in _beside(edge, net)}})
    return table


def _raw(frame: Any, point: tuple[float, ...]) -> Point:
    return point[0] - frame.net_offset_x, point[1] - frame.net_offset_y


def _middle(edge: Any) -> list[Point]:
    """The line up the middle of the lanes for cars, from the stop line back."""
    lanes = [lane for lane in edge.getLanes() if _car(lane)]
    first, last = ([point[:2] for point in lane.getShape()] for lane in (lanes[0], lanes[-1]))
    lengths = [sum(math.dist(a, b) for a, b in zip(line, line[1:])) for line in (first, last)]
    steps = max(2, int(max(lengths) / 2.0))
    pairs = [(_along(first[::-1], lengths[0] * step / steps), _along(last[::-1], lengths[1] * step / steps)) for step in range(steps + 1)]
    return [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in pairs]


def _stretch(edge: Any) -> list[Any]:
    """The road up to the stop line and the roads that lead straight into it, back to ``FAR_M``."""
    roads = [edge]
    while sum(road.getLength() for road in roads) < FAR_M:
        heading = _heading(*(point[:2] for point in roads[-1].getShape()[:2]))
        before = [(_bend(_heading(*(point[:2] for point in other.getShape()[-2:])), heading), other.getID(), other) for other in roads[-1].getIncoming()
                  if other not in roads and any(map(_car, other.getLanes()))]
        if not before or min(before)[0] > _SAME_WAY_DEG:
            break
        roads.append(min(before)[2])
    return roads


def _line(roads: list[Any]) -> list[Point]:
    return [point for road in roads for point in _middle(road)]


def _bend(first: float, second: float) -> float:
    return abs((first - second + 180.0) % 360.0 - 180.0)


def _beside(edge: Any, net: Any) -> list[Any]:
    """The other roads for cars that run beside the end of this one in its direction, whatever junction they end at: a slip road, or a turning lane
    that the map draws as a way of its own."""
    end, before = edge.getShape()[-1][:2], edge.getShape()[-2][:2]
    heading = _heading(before, end)
    in_a_row = {*edge.getIncoming(), *edge.getOutgoing(), edge}
    found = []
    for other, _away in net.getNeighboringEdges(*end, _BESIDE_M):
        if other in in_a_row or not any(map(_car, other.getLanes())):
            continue
        line = shapely.LineString([point[:2] for point in other.getShape()])
        place = line.project(shapely.Point(end))
        ahead, here = (line.interpolate(min(line.length, max(0.0, place + more))) for more in (0.0, -5.0))
        if place >= 5.0 and line.distance(shapely.Point(end)) <= _BESIDE_M and _bend(_heading((here.x, here.y), (ahead.x, ahead.y)), heading) <= _SAME_WAY_DEG:
            found.append(other)
    return sorted(found, key=lambda other: other.getID())


def _ground(imagery: dict[str, Any], stop: Point, fetch: Fetch) -> Image.Image:
    """The photo of the square round the stop line that holds both pictures, north up.

    A service answers any size with its own pixels repeated. Asked for these pixels themselves, the lines come out smooth when they are drawn larger.
    """
    side = math.ceil(2 * _HALF_M / float(imagery.get("resolution_m") or 1 / _NEAR_PX))
    return _crop(imagery, (stop[0] - _HALF_M, stop[1] - _HALF_M, stop[0] + _HALF_M, stop[1] + _HALF_M), (side, side), fetch)[0]


def _panel(imagery: dict[str, Any], axis: list[Point], others: list[list[Point]], ground: Image.Image, behind: float, scale: int) -> Image.Image:
    """One photo of an approach, cars driving upwards, with its marks. ``axis`` and ``others`` run from the stop line back, in the CRS of the photo."""
    stop, back = axis[0], _along(axis, 25.0)
    heading = math.radians(_heading(back, stop))
    reach = (math.hypot(WIDTH_M / 2, max(AHEAD_M, behind)) + 1.0) / (2 * _HALF_M) * ground.width
    side = int(reach * 2 / ground.width * 2 * _HALF_M * scale)
    photo = ground.resize((side, side), Image.Resampling.LANCZOS, box=(ground.width / 2 - reach, ground.height / 2 - reach,
                                                                      ground.width / 2 + reach, ground.height / 2 + reach))
    turned = photo.rotate(math.degrees(heading), resample=Image.Resampling.BICUBIC)
    middle = turned.width / 2
    width, height = int(WIDTH_M * scale), int((AHEAD_M + behind) * scale)
    panel = _lift_shadows(turned.crop((int(middle - width / 2), int(middle - AHEAD_M * scale), int(middle - width / 2) + width,
                                       int(middle - AHEAD_M * scale) + height)), scale)
    draw, font = ImageDraw.Draw(panel), ImageFont.load_default(size=15)

    def pixel(point: Point) -> tuple[float, float]:
        east, north = point[0] - stop[0], point[1] - stop[1]
        ahead, right = east * math.sin(heading) + north * math.cos(heading), east * math.cos(heading) - north * math.sin(heading)
        return width / 2 + right * scale, (AHEAD_M - ahead) * scale

    level = AHEAD_M * scale
    draw.polygon([(0, level - 10), (0, level + 10), (18, level)], fill=(255, 0, 0))
    draw.polygon([(width, level - 10), (width, level + 10), (width - 18, level)], fill=(255, 0, 0))
    for line, colour in ((axis, (255, 0, 0)), *((other, (40, 110, 255)) for other in others)):
        length = sum(math.dist(a, b) for a, b in zip(line, line[1:]))
        for step in range(int(min(length, 1.3 * behind) / _DOT_EVERY_M) + 1):
            x, y = pixel(_along(line, step * _DOT_EVERY_M))
            radius = 4 if step else 6
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=colour, outline="white")
    for metre in range(10, int(behind), 10):
        y = (AHEAD_M + metre) * scale
        draw.line((0, y, 10, y), fill=(255, 255, 0), width=2)
        draw.text((13, y - 9), str(metre), fill=(255, 255, 0), font=font, stroke_width=2, stroke_fill="black")
    title = str(imagery.get("label") or imagery.get("time") or "photo")
    draw.text((width / 2, 4), title, fill="white", font=font, stroke_width=2, stroke_fill="black", anchor="ma")
    return panel


def _lift_shadows(photo: Image.Image, scale: int) -> Image.Image:
    """The photo with its dark parts as bright as its light ones, so that lines in the shadow of a building can be seen."""
    from scipy.ndimage import uniform_filter

    values = np.asarray(photo).astype(float) / 255.0
    around = uniform_filter(values.mean(axis=2), int(6 * scale))[:, :, None]
    lifted = np.clip(values * (0.55 / np.maximum(around, 0.08)) ** 0.7, 0.0, 1.0)
    return Image.fromarray((np.clip((lifted - 0.5) * 1.35 + 0.5, 0.0, 1.0) * 255).astype("uint8"))
