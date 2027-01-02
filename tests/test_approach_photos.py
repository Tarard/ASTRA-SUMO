"""The photos of the approaches to lights: turned to the driving direction, and silent about what the network has."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image
from pyproj import Transformer

from astra_sumo.core.network.approach_photos import AHEAD_M, NEAR_M, WIDTH_M
from astra_sumo.tools.aerial_tools import sumo_review_approach_photos

needs_sumo = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")
J = (8.5333, 47.37)


@pytest.fixture
def net(tmp_path: Path) -> Path:
    """A crossing with a light: two roads side by side arrive from the west, the left one with two lanes, and one road from the south."""
    folder = tmp_path / "net"
    folder.mkdir()
    nodes = {"w": (8.5300, 47.37), "v": (8.5300, 47.36990), "j": J, "e": (8.5366, 47.37), "s": (8.5333, 47.367)}
    (folder / "n.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{lon}" y="{lat}" type="{"traffic_light" if name == "j" else "priority"}"/>'
        for name, (lon, lat) in nodes.items()) + "</nodes>", encoding="utf-8")
    edges = [("w", "j", 2), ("v", "j", 1), ("s", "j", 1), ("j", "e", 2)]
    (folder / "e.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{a}_{b}" from="{a}" to="{b}" numLanes="{lanes}" speed="13.9"/>' for a, b, lanes in edges) + "</edges>", encoding="utf-8")
    target = folder / "net.net.xml"
    subprocess.run(["netconvert", "--node-files", str(folder / "n.nod.xml"), "--edge-files", str(folder / "e.edg.xml"), "--proj.utm",
                    "--no-turnarounds", "--output-file", str(target)], check=True, capture_output=True)
    return target


def _photo(tmp_path: Path, north: tuple[int, int, int], south: tuple[int, int, int]) -> dict[str, object]:
    """600 m round the crossing at 0.5 m: one colour north of the road from the west, another one south of it."""
    x, y = Transformer.from_crs(4326, 32632, always_xy=True).transform(*J)
    image = Image.new("RGB", (1200, 1200), south)
    image.paste(north, (0, 0, 1200, 600))
    path = tmp_path / f"photo-{north[0]}.png"
    image.save(path)
    return {"path": str(path), "crs": "EPSG:32632", "bbox": [x - 300, y - 300, x + 300, y + 300], "resolution_m": 0.5, "attribution": "Test city", "licence": "CC0"}


@needs_sumo
def test_an_approach_is_drawn_upwards_and_the_network_is_told_apart(net: Path, tmp_path: Path) -> None:
    report = sumo_review_approach_photos(net_file=str(net), output_dir=str(tmp_path / "out"), imagery=_photo(tmp_path, (230, 60, 60), (60, 60, 230)))
    assert report["status"] == "measured" and len(report["approaches"]) == 3
    table = {row["edge_id"]: row for row in json.loads(Path(report["network_file"]).read_text(encoding="utf-8"))["approaches"]}
    west = table["w_j"]
    assert (west["car_lanes"], west["roads_beside"]) == (2, {"v_j": 1}) and west["heading_deg"] == pytest.approx(90, abs=3)
    with Image.open(tmp_path / "out" / "photos" / f"{west['approach']}.jpg") as picture:
        scale = picture.width / WIDTH_M
        assert picture.height == pytest.approx((AHEAD_M + NEAR_M) * scale, abs=2)
        # Cars from the west drive upwards, so north lies at the left and south at the right.
        left, right = picture.getpixel((int(3 * scale), int(30 * scale))), picture.getpixel((int(31 * scale), int(30 * scale)))
        assert left[0] > left[2] + 60 and right[2] > right[0] + 60
    # What the reader gets says nothing of edges or lanes.
    told = Path(report["approaches_file"]).read_text(encoding="utf-8")
    assert "car_lanes" not in told and "w_j" not in told and str(net) not in told


@needs_sumo
def test_several_photos_stand_side_by_side(net: Path, tmp_path: Path) -> None:
    sources = [_photo(tmp_path, (230, 60, 60), (230, 60, 60)), _photo(tmp_path, (60, 200, 60), (60, 200, 60))]
    report = sumo_review_approach_photos(net_file=str(net), output_dir=str(tmp_path / "out"), imagery=sources, edge_ids=["s_j"])
    assert report["status"] == "measured"
    with Image.open(tmp_path / "out" / "photos" / "0001.jpg") as picture:
        one, two = picture.getpixel((picture.width // 4 + 60, 300)), picture.getpixel((3 * picture.width // 4 + 60, 300))
        assert one[0] > one[1] + 60 and two[1] > two[0] + 60


@needs_sumo
def test_a_photo_without_its_source_is_refused(net: Path, tmp_path: Path) -> None:
    imagery = {key: value for key, value in _photo(tmp_path, (1, 1, 1), (1, 1, 1)).items() if key != "licence"}
    report = sumo_review_approach_photos(net_file=str(net), output_dir=str(tmp_path / "out"), imagery=imagery)
    assert report["status"] == "blocked" and "licence" in report["reason"]
