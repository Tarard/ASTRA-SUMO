from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import sumolib
from PIL import Image
from pyproj import Transformer

from astra_sumo.core.network.aerial_junctions import _crop, apply_aerial_edits, render_junction_views, wms_url
from astra_sumo.tools.aerial_tools import sumo_network_aerial_edits, sumo_review_junction_views

needs_sumo = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
J = (8.5333, 47.37)
CREDIT = {"attribution": "Test city", "licence": "CC0"}


@pytest.fixture
def net(tmp_path: Path) -> Path:
    """A signalised crossing: two lanes arrive from the west, one from the east and the south."""
    folder = tmp_path / "net"
    folder.mkdir()
    nodes = {"w": (8.5300, 47.37), "j": J, "e": (8.5366, 47.37), "s": (8.5333, 47.367), "n": (8.5333, 47.373)}
    (folder / "n.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{lon}" y="{lat}" type="{"traffic_light" if name == "j" else "priority"}"/>'
        for name, (lon, lat) in nodes.items()) + "</nodes>", encoding="utf-8")
    edges = [("w", "j", 2), ("e", "j", 1), ("s", "j", 1), ("j", "e", 1), ("j", "s", 1), ("j", "n", 1), ("j", "w", 1)]
    (folder / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{a}_{b}" from="{a}" to="{b}" numLanes="{lanes}" speed="13.9"/>' for a, b, lanes in edges) + "</edges>",
        encoding="utf-8")
    target = folder / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(folder / "n.nod.xml"), "--edge-files", str(folder / "e.edg.xml"),
                    "--proj.utm", "--no-turnarounds", "--output-file", str(target)], check=True, capture_output=True)
    return target


def _photo(tmp_path: Path) -> dict[str, object]:
    """A grey image of 400 m around the junction with a white square on its north-east quarter."""
    x, y = Transformer.from_crs(4326, 32632, always_xy=True).transform(*J)
    image = Image.new("RGB", (800, 800), (90, 90, 90))
    image.paste((255, 255, 255), (400, 0, 800, 400))
    path = tmp_path / "photo.png"
    image.save(path)
    return {"path": str(path), "crs": "EPSG:32632", "bbox": [x - 200, y - 200, x + 200, y + 200], "resolution_m": 0.5,
            **CREDIT}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@needs_sumo
def test_a_junction_view_has_the_photo_the_network_and_a_table_at_one_extent(net: Path, tmp_path: Path) -> None:
    imagery = _photo(tmp_path)
    before = _sha(Path(str(imagery["path"])))
    report = sumo_review_junction_views(net_file=str(net), output_dir=str(tmp_path / "views"), imagery=imagery, width_px=600)

    assert report["status"] == "measured" and [row["junction_id"] for row in report["views"]] == ["j"]
    folder = Path(report["views"][0]["folder"])
    view = json.loads((folder / "view.json").read_text(encoding="utf-8"))
    with Image.open(folder / "aerial.jpg") as aerial, Image.open(folder / "network.png") as drawing:
        # The same square of ground, north up: the white quarter of the photo is in the north-east of the crop.
        assert aerial.size == (600, 600) and drawing.width == 600 and drawing.height > 600
        assert aerial.getpixel((500, 100))[0] > 200 and aerial.getpixel((100, 500))[0] < 130
    west, south, east, north = view["bounds"]
    centre = Transformer.from_crs(4326, 32632, always_xy=True).transform(*J)
    assert east - west == pytest.approx(north - south) and west < centre[0] < east and south < centre[1] < north
    assert view["metres_per_pixel"] == pytest.approx((east - west) / 600, abs=1e-3)
    assert view["imagery_resolution_m"] == 0.5  # what the caller said the imagery has, not the pixels asked for
    # Every approach and exit has a label, its edge, its lanes and where each lane leads.
    approaches = {row["edge_id"]: row for row in view["approaches"]}
    exits = {row["label"]: row["edge_id"] for row in view["exits"]}
    assert set(approaches) == {"w_j", "e_j", "s_j"} and set(exits.values()) == {"j_e", "j_s", "j_n", "j_w"}
    assert sorted(row["label"] for row in view["approaches"]) == ["A1", "A2", "A3"]
    assert approaches["w_j"]["heading_deg"] == pytest.approx(90, abs=2) and len(approaches["w_j"]["lanes"]) == 2
    leads = {exits[target.split(":")[0]] for lane in approaches["s_j"]["lanes"] for target in lane["leads_to"]}
    edge = sumolib.net.readNet(str(net)).getEdge("s_j")
    assert leads == {other.getID() for other in edge.getOutgoing()}
    assert _sha(Path(str(imagery["path"]))) == before
    again = sumo_review_junction_views(net_file=str(net), output_dir=str(tmp_path / "views"), imagery=imagery)
    assert again["status"] == "blocked"


@needs_sumo
def test_imagery_comes_from_the_named_service_and_needs_its_credit(net: Path, tmp_path: Path) -> None:
    asked: list[str] = []

    def fetch(url: str) -> bytes:
        asked.append(url)
        buffer = io.BytesIO()
        Image.new("RGB", (300, 300), (10, 120, 10)).save(buffer, format="JPEG")
        return buffer.getvalue()

    service = {"wms_url": "https://example.invalid/wms", "layer": "photo", "crs": "EPSG:32632", "time": "2026", **CREDIT}
    report = render_junction_views(net_file=net, output_dir=tmp_path / "views", imagery=service, width_px=300, fetch=fetch)
    assert report["status"] == "measured" and len(asked) == 1
    for part in ("https://example.invalid/wms?", "REQUEST=GetMap", "LAYERS=photo", "CRS=EPSG:32632", "TIME=2026",
                 "WIDTH=300", "HEIGHT=300"):
        assert part in asked[0]
    assert wms_url(service, (1.0, 2.0, 3.0, 4.0), (10, 10)).count("BBOX=1.00,2.00,3.00,4.00") == 1
    without = sumo_review_junction_views(net_file=str(net), output_dir=str(tmp_path / "v2"),
                                         imagery={key: value for key, value in service.items() if key != "licence"})
    geographic = sumo_review_junction_views(net_file=str(net), output_dir=str(tmp_path / "v3"),
                                            imagery={**service, "crs": "EPSG:4326"})
    assert without["status"] == geographic["status"] == "blocked" and not asked[1:]


@needs_sumo
def test_edits_go_through_the_edit_path_one_after_the_other_and_leave_the_input_alone(net: Path, tmp_path: Path) -> None:
    views = render_junction_views(net_file=net, output_dir=tmp_path / "views", imagery=_photo(tmp_path), width_px=300)
    image = str(Path(views["views"][0]["folder"]) / "aerial.jpg")
    before = _sha(net)

    def edit(name: str, confidence: object, operation: str, params: dict, picture: str = image) -> dict:
        return {"id": name, "junction": "j", "image": picture, "confidence": confidence, "seen": "two lanes at the stop line",
                "operation": operation, "params": params}

    edits = tmp_path / "edits" / "edits.json"
    edits.parent.mkdir()
    edits.write_text(json.dumps({"schema": "astra.aerial-edits/v1", "net_file": str(net), "net_sha256": before, "edits": [
        edit("unsure", 0.3, "set_lane_count", {"edge_id": "e_j", "num_lanes": 3}),
        edit("south", 0.9, "set_lane_count", {"edge_id": "s_j", "num_lanes": 2}),
        edit("no-picture", 0.9, "set_lane_count", {"edge_id": "e_j", "num_lanes": 2}, picture="missing.jpg"),
        edit("signal", 0.9, "set_speed", {"lane_id": "e_j_0", "speed_m_s": 8.0}),
        edit("east", 0.8, "set_lane_count", {"edge_id": "e_j", "num_lanes": 2}),
    ]}), encoding="utf-8")
    report = sumo_network_aerial_edits(edits_file=str(edits), output_dir=str(tmp_path / "out"))

    assert (report["status"], report["applied"]) == ("measured", ["south", "east"])
    assert {row["id"]: row["reason"] for row in report["left_out"]} == {
        "unsure": "below_min_confidence", "no-picture": "image_missing", "signal": "operation_not_in_the_edit_format"}
    assert report["source_unchanged"] and _sha(net) == before == report["source_sha256"]
    candidate = sumolib.net.readNet(report["candidate_net_file"])
    assert (candidate.getEdge("s_j").getLaneNumber(), candidate.getEdge("e_j").getLaneNumber(),
            candidate.getEdge("w_j").getLaneNumber()) == (2, 2, 2)
    rows = {row["id"]: row for row in json.loads(Path(report["report_file"]).read_text(encoding="utf-8"))["edits"]}
    # The second edit starts from the candidate of the first, and each has its own change report and evidence.
    assert rows["east"]["source_net_file"] == rows["south"]["candidate_net_file"] != str(net)
    assert Path(rows["south"]["report_file"]).is_file() and rows["south"]["requested_effect_applied"] is True
    ledger = json.loads((tmp_path / "out/002-south/ledger.json").read_text(encoding="utf-8"))
    assert ledger["operations"][0]["evidence"][0]["sha256"] == _sha(Path(image))

    nothing = tmp_path / "edits" / "nothing.json"
    nothing.write_text(json.dumps({"schema": "astra.aerial-edits/v1", "net_file": str(net), "edits": [
        edit("unsure", 0.3, "set_lane_count", {"edge_id": "e_j", "num_lanes": 3})]}), encoding="utf-8")
    none = sumo_network_aerial_edits(edits_file=str(nothing), output_dir=str(tmp_path / "out2"))
    assert (none["status"], none["candidate_net_file"]) == ("no_effect", None)
    stale = tmp_path / "edits" / "stale.json"
    stale.write_text(json.dumps({"schema": "astra.aerial-edits/v1", "net_file": str(net), "net_sha256": "0" * 64, "edits": []}),
                     encoding="utf-8")
    assert sumo_network_aerial_edits(edits_file=str(stale), output_dir=str(tmp_path / "out3"))["status"] == "blocked"


def test_an_edit_id_with_a_backslash_and_an_image_extent_without_area_are_refused(tmp_path: Path) -> None:
    (tmp_path / "n.net.xml").write_text("<net/>", encoding="utf-8")
    edits = tmp_path / "edits.json"
    edits.write_text(json.dumps({"schema": "astra.aerial-edits/v1", "net_file": "n.net.xml",
                                 "edits": [{"id": "a\\..\\outside"}]}), encoding="utf-8")
    # On Windows a backslash leaves the output directory as a slash does.
    with pytest.raises(ValueError, match="name a directory"):
        apply_aerial_edits(edits_file=edits, output_dir=tmp_path / "out")
    assert not (tmp_path / "out").exists()

    photo = _photo(tmp_path)
    for bbox in ([10.0, 0.0, 10.0, 10.0], [float("-inf"), 0.0, float("inf"), 10.0]):
        with pytest.raises(ValueError, match="east > west"):
            _crop({**photo, "bbox": bbox}, (10.0, 0.0, 10.0, 10.0), (10, 10), lambda _url: b"")
