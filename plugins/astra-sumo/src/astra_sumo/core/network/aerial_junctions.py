"""Junction by junction: an aerial photo and the built network at the same extent, and edits read off the photo.

An optional step after a build. ``render_junction_views`` writes, for each junction, the aerial crop, the same crop
with the network drawn on it and short labels, and ``view.json`` that says which label is which edge, how many
lanes it has and where each lane leads. Somebody who can read a photo (a person, or the model that drives ASTRA)
compares the two and writes what differs as typed edits, each with the image it was read from and a confidence.
``apply_aerial_edits`` puts those edits on the network one after the other through the controlled edit path
(``verify_network_edit``, explore mode): every edit builds a new candidate from the last one, with its own change
report; the input network is never changed.

Nothing here looks at pixels. What a photo shows is the reader's judgement, so the code stays the same while
readers get better. The imagery source is a parameter: a WMS endpoint with a projected CRS in metres, or a
georeferenced image file.
"""
from __future__ import annotations

import io
import json
import math
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from pyproj import Transformer
from shapely.geometry import box

from ..artifact_io import write_json_atomic
from ..candidate_contracts import file_sha256
from ..reference.reference_spatial_registration import read_network_coordinate_frame
from .network_aerial_review import _draw, _metric_crs, _network

VIEW_SCHEMA, EDIT_SCHEMA, REPORT_SCHEMA = "astra.aerial-junction-views/v1", "astra.aerial-edits/v1", "astra.aerial-edit-report/v1"
# The scoped operations of the edit ledger a photo can support: junction extent and shape first, then lanes.
OPERATIONS = ("join_junctions", "absorb_reciprocal_fragment", "set_junction_shape", "move_stop_line", "set_lane_count",
              "set_edge_shape", "set_lane_width", "add_lane_connection", "delete_lane_connection", "suppress_turnaround")
Fetch = Callable[[str], bytes]


def wms_url(imagery: dict[str, Any], bounds: tuple[float, float, float, float], size: tuple[int, int]) -> str:
    """The WMS 1.3.0 GetMap request for a box in the service's projected CRS (east, north order)."""
    query = {"SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap", "LAYERS": imagery["layer"], "STYLES": "",
             "CRS": imagery["crs"], "BBOX": ",".join(f"{value:.2f}" for value in bounds), "WIDTH": size[0],
             "HEIGHT": size[1], "FORMAT": imagery.get("format", "image/jpeg")}
    if imagery.get("time"):
        query["TIME"] = imagery["time"]
    return imagery["wms_url"] + ("&" if "?" in imagery["wms_url"] else "?") + urllib.parse.urlencode(query, safe=",:/")


def _download(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "astra-sumo"})
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310 - the caller names the service
        return response.read()


def _crop(imagery: dict[str, Any], bounds: tuple[float, float, float, float], size: tuple[int, int],
          fetch: Fetch) -> tuple[Image.Image, str]:
    """The photo of ``bounds`` at ``size`` pixels, north up, and where it came from."""
    if imagery.get("wms_url"):
        url = wms_url(imagery, bounds, size)
        data = fetch(url)
        try:
            return Image.open(io.BytesIO(data)).convert("RGB"), url
        except OSError as exc:
            raise ValueError(f"the imagery service returned no image: {data[:200]!r}") from exc
    path = Path(imagery["path"]).resolve(strict=True)
    west, south, east, north = (float(value) for value in imagery["bbox"])
    if not (all(math.isfinite(value) for value in (west, south, east, north)) and east > west and north > south):
        raise ValueError("imagery bbox must be finite with east > west and north > south")
    if not (west <= bounds[0] and bounds[2] <= east and south <= bounds[1] and bounds[3] <= north):
        raise ValueError("the junction view reaches beyond the image")
    with Image.open(path) as image:
        image = image.convert("RGB")
        sx, sy = image.width / (east - west), image.height / (north - south)
        return image.resize(size, Image.Resampling.BICUBIC, box=(
            (bounds[0] - west) * sx, (north - bounds[3]) * sy, (bounds[2] - west) * sx, (north - bounds[1]) * sy)), str(path)


def _heading(first: tuple[float, float], second: tuple[float, float]) -> float:
    return round(math.degrees(math.atan2(second[0] - first[0], second[1] - first[1])) % 360.0, 1)


def _along(shape: list[tuple[float, float]], distance: float) -> tuple[float, float]:
    """The point ``distance`` metres along a polyline (its end when the line is shorter)."""
    for first, second in zip(shape, shape[1:]):
        length = math.dist(first, second)
        if length >= distance and length > 0:
            share = distance / length
            return first[0] + (second[0] - first[0]) * share, first[1] + (second[1] - first[1]) * share
        distance -= length
    return shape[-1]


def _car(lane: Any) -> bool:
    return lane.allows("passenger")


def _junction_view(net: Any, junction: Any, project: Callable[[float, float], tuple[float, float]],
                   bounds: tuple[float, float, float, float],
                   projected_car_nodes: list[tuple[Any, tuple[float, float]]] | None = None) -> tuple[dict[str, Any], list[tuple[str, tuple[float, float]]]]:
    """What the network has at a junction, with a label per edge, and where to write each label."""
    marks: list[tuple[str, tuple[float, float]]] = []
    incoming = [edge for edge in junction.getIncoming() if any(map(_car, edge.getLanes())) and len(edge.getShape()) >= 2]
    outgoing = [edge for edge in junction.getOutgoing() if any(map(_car, edge.getLanes())) and len(edge.getShape()) >= 2]
    incoming.sort(key=lambda edge: _heading(edge.getShape()[-2][:2], edge.getShape()[-1][:2]))
    outgoing.sort(key=lambda edge: _heading(edge.getShape()[0][:2], edge.getShape()[1][:2]))
    exit_label = {edge.getID(): f"X{number}" for number, edge in enumerate(outgoing, 1)}
    rows_in, rows_out = [], []
    for number, edge in enumerate(incoming, 1):
        shape = [point[:2] for point in edge.getShape()]
        lanes = []
        for lane in edge.getLanes():
            leads = sorted({f"{exit_label.get(connection.getTo().getID(), connection.getTo().getID())}:{connection.getToLane().getIndex()}"
                            for connection in lane.getOutgoing()})
            lanes.append({"index": lane.getIndex(), "cars": _car(lane), "width_m": round(lane.getWidth(), 2), "leads_to": leads})
            reverse = [point[:2] for point in reversed(lane.getShape())]
            marks.append((str(lane.getIndex()), project(*_along(reverse, 3.0))))
        rows_in.append({"label": f"A{number}", "edge_id": edge.getID(), "from_junction": edge.getFromNode().getID(),
                        "heading_deg": _heading(shape[-2], shape[-1]), "length_m": round(edge.getLength(), 1),
                        "speed_m_s": round(edge.getSpeed(), 2), "name": edge.getName() or "", "lanes": lanes})
        marks.append((f"A{number}", project(*_along(list(reversed(shape)), 14.0))))
    for number, edge in enumerate(outgoing, 1):
        shape = [point[:2] for point in edge.getShape()]
        rows_out.append({"label": f"X{number}", "edge_id": edge.getID(), "to_junction": edge.getToNode().getID(),
                         "heading_deg": _heading(shape[0], shape[1]), "length_m": round(edge.getLength(), 1),
                         "name": edge.getName() or "",
                         "lanes": [{"index": lane.getIndex(), "cars": _car(lane), "width_m": round(lane.getWidth(), 2)}
                                   for lane in edge.getLanes()]})
        marks.append((f"X{number}", project(*_along(shape, 14.0))))
    centre = project(*junction.getCoord()[:2])
    marks.append(("J", centre))
    extent_x0, extent_y0, extent_x1, extent_y1 = bounds
    others = []
    if projected_car_nodes is None:
        node_iter = [
            (other, project(*other.getCoord()[:2]))
            for other in net.getNodes()
            if other.getType() not in {"internal", "dead_end"}
            and any(any(map(_car, edge.getLanes())) for edge in [*other.getIncoming(), *other.getOutgoing()])
        ]
    else:
        node_iter = projected_car_nodes
    jid = junction.getID()
    for other, place in node_iter:
        if other.getID() == jid:
            continue
        if extent_x0 <= place[0] <= extent_x1 and extent_y0 <= place[1] <= extent_y1:
            others.append((math.dist(place, centre), other, place))
    neighbours = []
    for number, (distance, other, place) in enumerate(sorted(others, key=lambda item: (item[0], item[1].getID())), 1):
        neighbours.append({"label": f"N{number}", "junction_id": other.getID(), "type": other.getType(),
                           "distance_m": round(distance, 1)})
        marks.append((f"N{number}", place))
    shape = [project(*point[:2]) for point in junction.getShape()]
    view = {"junction_id": junction.getID(), "type": junction.getType(), "label": "J",
            "across_m": round(max((math.dist(a, b) for a in shape for b in shape), default=0.0), 1),
            "shape": [[round(x - centre[0], 2), round(y - centre[1], 2)] for x, y in shape],
            "approaches": rows_in, "exits": rows_out, "other_junctions_in_view": neighbours}
    return view, marks


def _labels(panel: Image.Image, marks: list[tuple[str, tuple[float, float]]], bounds: tuple[float, float, float, float],
            size: tuple[int, int]) -> None:
    draw, font = ImageDraw.Draw(panel), ImageFont.load_default(size=15)
    small = ImageFont.load_default(size=11)
    for text, (x, y) in marks:
        px = (x - bounds[0]) / (bounds[2] - bounds[0]) * size[0]
        py = (bounds[3] - y) / (bounds[3] - bounds[1]) * size[1] + 24  # the drawing starts under a title line
        if not (0 <= px <= size[0] and 24 <= py <= size[1] + 24):
            continue
        if text.isdigit():  # a lane index at its stop line
            draw.text((px - 3, py - 6), text, fill="white", font=small, stroke_width=2, stroke_fill="black")
            continue
        left, top, right, bottom = draw.textbbox((px, py), text, font=font, anchor="mm")
        fill = {"A": (0, 90, 200), "X": (200, 80, 0), "N": (90, 90, 90), "J": (170, 0, 120)}[text[0]]
        draw.rectangle((left - 3, top - 2, right + 3, bottom + 2), fill=fill, outline="white")
        draw.text((px, py), text, fill="white", font=font, anchor="mm")


def render_junction_views(*, net_file: str | Path, output_dir: str | Path, imagery: dict[str, Any],
                          junction_ids: list[str] | None = None, margin_m: float = 45.0, width_px: int = 1100,
                          limit: int | None = None, fetch: Fetch | None = None) -> dict[str, Any]:
    """Write ``<output_dir>/junctions/<n>/aerial.jpg``, ``network.png`` and ``view.json`` for each junction.

    Without ``junction_ids`` every signalised junction with car approaches is drawn, largest first. ``imagery`` is
    ``{"wms_url", "layer", "crs", optional "time" and "format"}`` or ``{"path", "crs", "bbox"}`` for an image file
    whose outer edges are ``bbox`` (west, south, east, north); both need ``attribution`` and ``licence``.
    ``resolution_m``, the ground resolution the imagery really has, is passed on to every ``view.json``: a service
    answers any request size, so the pixels of a view say nothing about what can be read in it.
    """
    import sumolib

    net_file, output_dir = Path(net_file).resolve(strict=True), Path(output_dir).resolve()
    if (output_dir / "views.json").exists():
        raise ValueError("output_dir already holds junction views")
    if not imagery.get("attribution") or not imagery.get("licence"):
        raise ValueError("imagery needs its attribution and licence")
    if not 256 <= int(width_px) <= 4096 or not 5.0 <= float(margin_m) <= 300.0:
        raise ValueError("width_px is 256 to 4096 and margin_m 5 to 300")
    image_crs = _metric_crs(imagery["crs"])
    frame = read_network_coordinate_frame(net_file)
    transformer = Transformer.from_crs(_metric_crs(frame.projection), image_crs, always_xy=True, allow_ballpark=False)

    def project(x: float, y: float) -> tuple[float, float]:
        return transformer.transform(x - frame.net_offset_x, y - frame.net_offset_y, errcheck=True)

    net = sumolib.net.readNet(str(net_file), withInternal=False)
    if junction_ids:
        junctions = [net.getNode(junction_id) for junction_id in junction_ids]
    else:
        junctions = [node for node in net.getNodes() if node.getType().startswith("traffic_light")
                     and any(any(map(_car, edge.getLanes())) for edge in node.getIncoming())]
        junctions.sort(key=lambda node: (-len(node.getIncoming()), node.getID()))
    junctions = junctions[:limit] if limit else junctions
    if not junctions:
        raise ValueError("no junction to draw")
    objects, _frame_record = _network(net_file, image_crs)
    car_nodes = [
        node for node in net.getNodes()
        if node.getType() not in {"internal", "dead_end"}
        and any(any(map(_car, edge.getLanes())) for edge in [*node.getIncoming(), *node.getOutgoing()])
    ]
    if car_nodes:
        raw_xs = [node.getCoord()[0] - frame.net_offset_x for node in car_nodes]
        raw_ys = [node.getCoord()[1] - frame.net_offset_y for node in car_nodes]
        proj_xs, proj_ys = transformer.transform(raw_xs, raw_ys, errcheck=True)
        projected_car_nodes = list(zip(car_nodes, zip(proj_xs, proj_ys)))
    else:
        projected_car_nodes = []
    attribution = f"{imagery['attribution']} | {imagery['licence']}"
    views = []
    for number, junction in enumerate(junctions, 1):
        points = [project(*point[:2]) for point in junction.getShape()] or [project(*junction.getCoord()[:2])]
        xs, ys = [point[0] for point in points], [point[1] for point in points]
        half = max(max(xs) - min(xs), max(ys) - min(ys)) / 2 + float(margin_m)
        centre = ((max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2)
        bounds = (centre[0] - half, centre[1] - half, centre[0] + half, centre[1] + half)
        size = (int(width_px), int(width_px))
        folder = output_dir / "junctions" / f"{number:03d}"
        folder.mkdir(parents=True, exist_ok=True)
        photo, source = _crop(imagery, bounds, size, fetch or _download)
        photo = photo if photo.size == size else photo.resize(size, Image.Resampling.BICUBIC)
        photo.save(folder / "aerial.jpg", quality=92)
        extent = box(*bounds)
        panel, _visible = _draw(photo, [row for row in objects if row["surface"].intersects(extent)], bounds,
                                f"Junction {number:03d} {junction.getID()[:70]}", attribution=attribution)
        view, marks = _junction_view(net, junction, project, bounds, projected_car_nodes=projected_car_nodes)
        _labels(panel, marks, bounds, size)
        panel.save(folder / "network.png")
        view.update(view=f"{number:03d}", crs=imagery["crs"], bounds=[round(value, 2) for value in bounds],
                    metres_per_pixel=round(2 * half / size[0], 4), imagery_resolution_m=imagery.get("resolution_m"),
                    north_up=True, aerial="aerial.jpg",
                    network="network.png", imagery_source=source)
        write_json_atomic(folder / "view.json", view)
        views.append({"view": f"{number:03d}", "junction_id": junction.getID(), "approaches": len(view["approaches"]),
                      "across_m": view["across_m"], "folder": str(folder)})
    report = {"schema": VIEW_SCHEMA, "status": "measured", "net_file": str(net_file), "net_sha256": file_sha256(net_file),
              "imagery": {key: value for key, value in imagery.items()}, "margin_m": margin_m, "width_px": width_px,
              "views": views, "views_file": str(output_dir / "views.json"),
              "labels": "J the junction; A<n> an approach edge with lane indices at its stop line (0 is the right "
                        "lane); X<n> an exit edge; N<n> another junction in the view. view.json maps every label "
                        "to its id.",
              "edit_schema": EDIT_SCHEMA, "edit_operations": list(OPERATIONS)}
    write_json_atomic(output_dir / "views.json", report)
    return report


def apply_aerial_edits(*, edits_file: str | Path, output_dir: str | Path, min_confidence: float = 0.6,
                       netconvert_binary: str = "netconvert") -> dict[str, Any]:
    """Apply the edits of an edit file in order, each through ``verify_network_edit`` on the candidate before it.

    The file is ``{"schema": "astra.aerial-edits/v1", "net_file": ..., "edits": [...]}``; an edit has ``id``,
    ``junction``, ``image`` (the picture it was read from, relative to the file), ``confidence`` (0 to 1), ``seen``
    (what the picture shows) and one typed ``operation`` with its ``params``. An edit under ``min_confidence``,
    without its image or that the edit path blocks is left out and reported; the others chain.
    """
    from .network_edit_applicability import verify_network_edit

    edits_file, output_dir = Path(edits_file).resolve(strict=True), Path(output_dir).resolve()
    payload = json.loads(edits_file.read_text(encoding="utf-8"))
    if payload.get("schema") != EDIT_SCHEMA or not isinstance(payload.get("edits"), list):
        raise ValueError(f"an edit file has schema {EDIT_SCHEMA} and a list of edits")
    if (output_dir / "aerial-edits.json").exists():
        raise ValueError("output_dir already holds an edit report")
    source = Path(payload["net_file"])
    source = (source if source.is_absolute() else edits_file.parent / source).resolve(strict=True)
    source_sha = file_sha256(source)
    if payload.get("net_sha256") not in (None, "", source_sha):
        raise ValueError("net_sha256 of the edit file is not the hash of net_file")
    if not 0.0 <= float(min_confidence) <= 1.0:
        raise ValueError("min_confidence is between 0 and 1")
    ids = [str(edit.get("id", "")) for edit in payload["edits"]]
    if "" in ids or len(set(ids)) != len(ids) or any("/" in name or "\\" in name or name.startswith(".") for name in ids):
        raise ValueError("every edit needs an id of its own that can name a directory")
    output_dir.mkdir(parents=True, exist_ok=True)
    current, rows = source, []
    for number, edit in enumerate(payload["edits"], 1):
        row: dict[str, Any] = {key: edit.get(key) for key in ("id", "junction", "image", "confidence", "seen", "operation", "params")}
        rows.append(row)
        image = edits_file.parent / str(edit.get("image") or "")
        confidence = edit.get("confidence")
        if edit.get("operation") not in OPERATIONS or not isinstance(edit.get("params"), dict):
            row.update(status="blocked", reason="operation_not_in_the_edit_format")
        elif not edit.get("image") or not image.is_file():
            row.update(status="blocked", reason="image_missing")
        elif not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0.0 <= confidence <= 1.0:
            row.update(status="blocked", reason="confidence_is_not_between_0_and_1")
        elif confidence < min_confidence:
            row.update(status="no_effect", reason="below_min_confidence")
        if "status" in row:
            continue
        folder = output_dir / f"{number:03d}-{edit['id']}"
        folder.mkdir()
        ledger = folder / "ledger.json"
        write_json_atomic(ledger, {"schema": "torii.corridor_edit_ledger.v1", "source_net_file": str(current),
                                   "source_sha256": file_sha256(current),
                                   "operations": [{"id": edit["id"], "operation": edit["operation"], "status": "candidate",
                                                   "params": edit["params"], "rationale": str(edit.get("seen") or ""),
                                                   "evidence": [{"path": str(image.resolve()), "sha256": file_sha256(image)}]}]})
        try:
            result = verify_network_edit(ledger_file=ledger, output_dir=folder / "edit", netconvert_binary=netconvert_binary,
                                         mode="explore")
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            row.update(status="blocked", reason=f"edit_path_failed: {type(exc).__name__}: {exc}"[:400])
            continue
        construction = result.get("construction") or {}
        geometry = construction.get("geometry_preservation") or {}
        movements = construction.get("road_movement_preservation") or {}
        candidate = Path(str(result.get("candidate_net_file") or ""))
        row.update(status=str(result.get("status", "blocked")), report_file=str(result.get("report_file", "")),
                   source_net_file=str(current), requested_effect_applied=construction.get("requested_effect_applied"),
                   lanes_outside_the_edit_with_another_shape=geometry.get("outside_lane_count_with_shape_changes"),
                   road_movements_added=len(movements.get("added") or []), road_movements_lost=len(movements.get("lost") or []),
                   new_protected_green_conflicts=len(construction.get("new_protected_green_conflicts") or []),
                   routeability=(result.get("candidate_routeability") or {}).get("routeability_status"),
                   warnings=[*(result.get("warnings") or []), *(construction.get("warnings") or [])][:12])
        if row["status"] == "measured" and candidate.is_file() and construction.get("requested_effect_applied") is not False:
            row.update(candidate_net_file=str(candidate), candidate_sha256=file_sha256(candidate))
            current = candidate
        elif row["status"] == "measured":
            row.update(status="blocked", reason="the_edit_path_wrote_no_candidate_with_the_requested_effect")
        else:
            row.setdefault("reason", str(result.get("reason") or "the_edit_path_did_not_measure_the_edit"))
    applied = [row["id"] for row in rows if row.get("candidate_net_file")]
    report = {"schema": REPORT_SCHEMA, "status": "measured" if applied else "no_effect", "edits_file": str(edits_file),
              "source_net_file": str(source), "source_sha256": source_sha, "source_unchanged": file_sha256(source) == source_sha,
              "min_confidence": min_confidence, "applied": applied,
              "left_out": [{"id": row["id"], "status": row["status"], "reason": row.get("reason", "")}
                           for row in rows if not row.get("candidate_net_file")],
              "candidate_net_file": str(current) if applied else None,
              "candidate_sha256": file_sha256(current) if applied else None,
              "report_file": str(output_dir / "aerial-edits.json")}
    if not applied:
        report["reason"] = "no_edit_was_applied"
    write_json_atomic(output_dir / "aerial-edits.json", {**report, "edits": rows})
    return report
