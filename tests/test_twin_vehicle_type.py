"""A car type from cited evidence, and aerial strips to read queue spacing off."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from astra_sumo import cli
from astra_sumo.core.network.aerial_queue_strips import render_queue_strips
from astra_sumo.core.twin_vehicle_type import fit_vehicle_type, queue_headways, read_evidence, read_vehicle_type
from astra_sumo.tools.digital_twin_tools import sumo_detector_twin, sumo_twin_vehicle_type

needs_sumo = pytest.mark.skipif(not shutil.which("netconvert") or not shutil.which("sumo"), reason="SUMO required")


def test_evidence_needs_a_source_and_a_plausible_value():
    with pytest.raises(ValueError, match="source"):
        read_evidence({"queue_spacing_m": {"value": 6.8}})
    with pytest.raises(ValueError, match="outside"):
        read_evidence({"discharge_headway_s": {"value": 18, "source": "typo"}})
    with pytest.raises(ValueError, match="not"):
        read_evidence({"accel": {"value": 3, "source": "x"}})
    assert read_evidence({"queue_spacing_m": {"value": "6.8", "source": "photo", "samples": 18}}) == {
        "queue_spacing_m": {"value": 6.8, "source": "photo", "samples": 18}}


def test_headways_start_at_the_fifth_vehicle_of_each_queue(tmp_path):
    times = [10, 13, 15, 17, 19, 21, 60, 62, 64, 66, 68.5]
    events = tmp_path / "events.xml"
    events.write_text("<instant>" + "".join(
        f'<instantOut time="{time}" state="leave" occupancy="0.5"/>' for time in times)
        + '<instantOut time="69" state="leave"/></instant>')
    assert queue_headways(events) == [2, 2, 2.5]


def test_a_spacing_shorter_than_the_vehicle_is_refused(tmp_path):
    result = sumo_twin_vehicle_type(evidence={"queue_spacing_m": {"value": 5.2, "source": "photo"}},
                                    output_dir=str(tmp_path / "out"))
    assert result["status"] == "blocked" and "vehicle length" in result["reason"]


@needs_sumo
def test_the_fitted_type_reaches_the_cited_headway_and_spacing(tmp_path):
    evidence = {"queue_spacing_m": {"value": 6.6, "source": "photo A"},
                "vehicle_length_m": {"value": 4.4, "source": "report B"},
                "discharge_headway_s": {"value": 1.8, "source": "handbook C"}}
    report = fit_vehicle_type(evidence=evidence, output_dir=tmp_path / "type")
    assert report["status"] == "measured"
    assert report["vtype"]["length"] == 4.4 and report["vtype"]["minGap"] == pytest.approx(2.2)
    assert report["reached"]["queue_spacing_m"] == pytest.approx(6.6)
    assert abs(report["reached"]["discharge_headway_s"] - 1.8) <= 0.05
    slower = fit_vehicle_type(evidence={**evidence, "discharge_headway_s": {"value": 2.1, "source": "survey D"}},
                              output_dir=tmp_path / "slower")
    assert slower["vtype"]["sigma"] > report["vtype"]["sigma"]
    stored = read_vehicle_type(Path(report["file"]))
    assert stored["vtype"] == report["vtype"]
    assert stored["evidence"]["discharge_headway_s"]["source"] == "handbook C"


@needs_sumo
def test_a_headway_no_driver_setting_reaches_is_blocked(tmp_path):
    report = fit_vehicle_type(evidence={"discharge_headway_s": {"value": 1.25, "source": "too good"}},
                              output_dir=tmp_path / "type")
    assert report["status"] == "blocked" and report["reason"] == "discharge_headway_outside_what_sigma_reaches"
    with pytest.raises(ValueError):
        read_vehicle_type(Path(report["file"]))


def test_twin_refuses_a_vehicle_type_file_that_did_not_reach_its_targets(tmp_path):
    net = tmp_path / "net.xml"
    net.write_text("<net/>")
    bad = tmp_path / "vehicle-type.json"
    bad.write_text(json.dumps({"schema": "astra.vehicle-type/v1", "status": "blocked"}))
    result = sumo_detector_twin(net_file=str(net), detectors_csv=str(net), counts_csv=str(net),
                                output_dir=str(tmp_path / "out"), fit_method="calibrators",
                                supply={"vehicle_type_file": str(bad)})
    assert result["status"] == "blocked" and "vehicle-type" in result["reason"]
    assert not (tmp_path / "out").exists()


@needs_sumo
def test_twin_inserts_the_evidence_car_and_records_its_sources(tmp_path, monkeypatch):
    from astra_sumo.core import twin_calibrators

    nodes, edges, net = (tmp_path / name for name in ("n.nod.xml", "e.edg.xml", "road.net.xml"))
    nodes.write_text("<nodes>" + "".join(f'<node id="{i}" x="{i * 600}" y="0"/>' for i in range(5)) + "</nodes>")
    edges.write_text("<edges>" + "".join(f'<edge id="e{i}" from="{i}" to="{i+1}"/>' for i in range(4)) + "</edges>")
    subprocess.run(["netconvert", "-n", str(nodes), "-e", str(edges), "-o", str(net)], check=True)
    car = tmp_path / "vehicle-type.json"
    car.write_text(json.dumps({"schema": "astra.vehicle-type/v1", "status": "measured",
                               "vtype": {"length": 4.5, "minGap": 2.3, "sigma": 0.4},
                               "evidence": {"queue_spacing_m": {"value": 6.8, "source": "photo A"}}}))
    detectors, counts = tmp_path / "detectors.csv", tmp_path / "counts.csv"
    detectors.write_text("detector_id,edge_id,pos\nfit,e0,0.10\n")
    counts.write_text("detector_id,begin,end,count\nfit,0,900,60\n")
    request = tmp_path / "build.json"
    request.write_text(json.dumps({"net_file": str(net), "detectors_csv": str(detectors), "counts_csv": str(counts),
                                   "output_dir": str(tmp_path / "twin"), "seed": 1, "fit_method": "calibrators",
                                   "supply": {"vehicle_type_file": str(car), "unserved_phases": "keep"}}))
    monkeypatch.setattr(twin_calibrators, "RANDOM_TRIPS", 200)
    assert cli.main(["twin", "build", str(request)]) == 0
    report = json.loads((tmp_path / "twin" / "twin.manifest.json").read_text())
    assert report["status"] == "measured"
    fit = report["stages"]["fit"]
    assert fit["vehicle_type"]["vtype"] == {"length": 4.5, "minGap": 2.3, "sigma": 0.4}
    assert fit["vehicle_type"]["evidence"]["queue_spacing_m"]["source"] == "photo A"
    assert fit["passage_plan"]["policy"] is None
    # a loop 0.1 m from the lane start sees every inserted vehicle pass
    assert report["stages"]["comparison"]["scorecards"]["fit"]["per_interval"]["MAE"] == 0


@needs_sumo
def test_queue_strips_turn_the_approach_to_the_driving_direction(tmp_path):
    nodes, edges, net = (tmp_path / name for name in ("n.nod.xml", "e.edg.xml", "x.net.xml"))
    nodes.write_text('<nodes><node id="c" x="10.0" y="53.55" type="traffic_light"/><node id="s" x="10.0" y="53.548"/>'
                     '<node id="n" x="10.0" y="53.552"/><node id="w" x="9.997" y="53.55"/>'
                     '<node id="e" x="10.003" y="53.55"/></nodes>')
    edges.write_text("<edges>" + "".join(
        f'<edge id="{a}{b}" from="{a}" to="{b}" numLanes="2"/>' for a, b in ("sc", "cn", "wc", "ce")) + "</edges>")
    subprocess.run(["netconvert", "-n", str(nodes), "-e", str(edges), "-o", str(net), "--proj.utm"],
                   check=True)
    asked = []

    def fetch(url: str) -> bytes:
        asked.append(url)
        buffer = io.BytesIO()
        Image.new("RGB", (64, 64), "gray").save(buffer, "PNG")
        return buffer.getvalue()

    imagery = {"wms_url": "https://example.invalid/wms", "layer": "dop", "crs": "EPSG:25832",
               "attribution": "someone", "licence": "some licence"}
    report = render_queue_strips(net_file=net, output_dir=tmp_path / "out", imagery=imagery, times=["2025", "2026"],
                                 length_m=40, limit=5, fetch=fetch)
    assert report["status"] == "measured"
    assert sorted({row["edge_id"] for row in report["strips"]}) == ["sc", "wc"]
    assert len(report["strips"]) == 4 and len(asked) == 4 and any("TIME=2026" in url for url in asked)
    with Image.open(tmp_path / "out" / "strips" / report["strips"][0]["strip"]) as strip:
        assert strip.width == 40 * 20 and strip.width > strip.height
    with pytest.raises(ValueError, match="already"):
        render_queue_strips(net_file=net, output_dir=tmp_path / "out", imagery=imagery, fetch=fetch)
    with pytest.raises(ValueError, match="attribution"):
        render_queue_strips(net_file=net, output_dir=tmp_path / "other", imagery={"wms_url": "x", "layer": "y",
                                                                               "crs": "EPSG:25832"}, fetch=fetch)
