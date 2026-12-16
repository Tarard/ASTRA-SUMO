import json
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.candidate_contracts import file_sha256
from astra_sumo.core.road.road_hierarchy import build_road_hierarchy_variant, select_road_hierarchy
from astra_sumo.core.road.road_scope import road_hierarchy_tier


@pytest.mark.parametrize("kind,tier", [("highway.primary", "major"), ("highway.secondary_link", "major"),
    ("highway.tertiary", "collector"), ("highway.tertiary_link", "collector"),
    ("highway.residential", "local"), ("highway.unclassified", "local"),
    ("highway.service", "local"), ("custom", "unknown"), ("highway.road", "unknown"),
    ("highway.service|highway.primary", "major")])
def test_coarse_road_tier_uses_source_type(kind, tier):
    assert road_hierarchy_tier(kind) == tier


def _network():
    root = ET.Element("net", version="1.20")
    definitions = [("main-a", "w", "a", "primary"), ("connector", "a", "b", "tertiary"),
        ("main-b", "b", "e", "primary"), ("side-1", "a", "c", "residential"),
        ("side-2", "c", "d", "service"), ("side-3", "d", "f", "service"),
        ("detector-road", "x", "y", "tertiary")]
    for identity, first, last, kind in definitions:
        edge = ET.SubElement(root, "edge", id=identity, **{"from": first, "to": last}, type=f"highway.{kind}", priority="99")
        ET.SubElement(edge, "lane", id=identity + "_0", index="0", allow="passenger", length="20", shape="0,0 20,0")
        for node in (first, last):
            if root.find(f"junction[@id='{node}']") is None:
                ET.SubElement(root, "junction", id=node, x="0", y="0")
    for first, last in [("main-a", "connector"), ("connector", "main-b"),
                        ("main-a", "side-1"), ("side-1", "side-2"), ("side-2", "side-3")]:
        ET.SubElement(root, "connection", **{"from": first, "to": last}, fromLane="0", toLane="0")
    return root


def test_hierarchy_keeps_detector_road_and_approaches_without_return_loops():
    root = _network()
    before = ET.tostring(root)
    report = select_road_hierarchy(root, protected_edge_ids=["detector-road"])
    assert "protected_road" in next(row for row in report["roads"] if row["edge_id"] == "detector-road")["reasons"]
    assert "connector" in report["selected_edge_ids"]
    assert "side-1" in report["selected_edge_ids"]
    assert report["excluded_edge_ids"] == ["side-2", "side-3"]
    assert not any(row["from"] == "main-b" and row["to"] == "main-a" for row in report["movements"])
    assert any(row["from"] == "main-a" and row["to"] == "main-b" for row in report["movements"])
    assert any(row["cut_roads"] == ["side-2"] and row["exit_edges"] == ["side-1"] for row in report["boundaries"])
    assert ET.tostring(root) == before
    assert all(row.get("priority") == "99" for row in root.findall("edge"))


def test_short_entry_keeps_real_upstream_context_without_promoting_a_new_core():
    root = ET.Element("net", version="1.27")
    definitions = [("source", "a", "b", 16, "residential"), ("fragment", "b", "c", .2, "residential"),
                   ("entry", "c", "d", .35, "residential"), ("main", "d", "e", 100, "primary")]
    for key, first, last, length, kind in definitions:
        edge = ET.SubElement(root, "edge", id=key, **{"from": first, "to": last}, type="highway." + kind)
        ET.SubElement(edge, "lane", id=key + "_0", index="0", allow="passenger", length=str(length))
        for node in (first, last):
            if root.find(f"junction[@id='{node}']") is None:
                ET.SubElement(root, "junction", id=node)
    for first, last in (("source", "fragment"), ("fragment", "entry"), ("entry", "main")):
        ET.SubElement(root, "connection", **{"from": first, "to": last}, fromLane="0", toLane="0")
    original = ET.tostring(root)
    baseline = select_road_hierarchy(root)
    assert set(baseline["selected_edge_ids"]) == {"entry", "main"}
    buffered = select_road_hierarchy(root, entry_min_lane_length_m=7.5)
    assert set(buffered["selected_edge_ids"]) == {"source", "fragment", "entry", "main"}
    assert buffered["entry_insertion_context"]["extensions"][0]["source_path"] == ["source", "fragment", "entry"]
    assert not buffered["entry_insertion_context"]["unresolved_entries"]
    assert {key for zone in buffered["boundaries"] for key in zone["entry_edges"]} == {"source"}
    assert next(r for r in buffered["roads"] if r["edge_id"] == "source")["reasons"] == ["entry_insertion_context"]
    assert ET.tostring(root) == original
    unavailable = select_road_hierarchy(root, entry_min_lane_length_m=20)
    assert set(unavailable["selected_edge_ids"]) == {"entry", "main"}
    assert unavailable["entry_insertion_context"]["unresolved_entries"][0]["edge_id"] == "entry"


def test_entry_context_does_not_use_a_source_turnaround():
    root = _network()
    root.find("edge[@id='side-1']/lane").set("length", ".35")
    # This side road would require turning back from the removed road to become an entry.
    root.find("connection[@from='side-1']").set("from", "side-2")
    root.find("connection[@to='side-2']").set("to", "side-1")
    root.find("connection[@from='side-2'][@to='side-1']").set("dir", "t")
    report = select_road_hierarchy(root, entry_min_lane_length_m=7.5)
    assert not report["entry_insertion_context"]["extensions"]
    assert "side-2" not in report["selected_edge_ids"]


@pytest.mark.skipif(not shutil.which("netconvert") or not shutil.which("sumo"), reason="SUMO binaries required")
def test_native_real_entry_context_supports_stopped_vehicle_bodies(tmp_path):
    from astra_sumo.core.detector_demand_replay import run_point_detector_demand
    nodes, roads, source = [tmp_path / name for name in ("nodes.xml", "roads.xml", "source.net.xml")]
    nodes.write_text('''<nodes><node id="a" x="0" y="0"/><node id="b" x="20" y="0"/>
      <node id="j" x="20.35" y="0" type="traffic_light"/><node id="z" x="120.35" y="0"/></nodes>''', encoding="utf-8")
    roads.write_text('''<edges><type id="highway.primary"/><type id="highway.residential"/>
      <edge id="source" from="a" to="b" type="highway.residential"/>
      <edge id="stub" from="b" to="j" type="highway.residential"/>
      <edge id="main" from="j" to="z" type="highway.primary"/></edges>''', encoding="utf-8")
    compiled = subprocess.run([shutil.which("netconvert"), "-n", str(nodes), "-e", str(roads), "-o", str(source)],
        capture_output=True, text=True, timeout=30)
    assert compiled.returncode == 0, compiled.stderr
    tree = ET.parse(source)
    program = tree.getroot().find("tlLogic[@id='j']")
    for phase in list(program):
        program.remove(phase)
    ET.SubElement(program, "phase", duration="60", state="r")
    ET.SubElement(program, "phase", duration="60", state="G")
    tree.write(source, encoding="utf-8", xml_declaration=True)
    original = source.read_bytes()
    unbuffered = select_road_hierarchy(tree.getroot())
    assert "source" not in unbuffered["selected_edge_ids"]
    buffered = build_road_hierarchy_variant(net_file=source, output_dir=tmp_path / "scope", entry_min_lane_length_m=7.5)
    assert buffered["status"] == "no_effect", buffered
    plan = json.loads((tmp_path / "scope/selection.json").read_text(encoding="utf-8"))
    assert plan["entry_insertion_context"]["extensions"][0]["added_edges"] == ["source"]
    routes, loops, expected = [tmp_path / name for name in ("demand.xml", "loops.xml", "counts.csv")]
    demand = ET.Element("routes")
    for index in range(10):
        vehicle = ET.SubElement(demand, "vehicle", id=str(index), depart=str(index * 3), departSpeed="max")
        ET.SubElement(vehicle, "route", edges="source stub main")
    ET.ElementTree(demand).write(routes, encoding="utf-8", xml_declaration=True)
    loops.write_text('<additional><inductionLoop id="field" lane="main_0" pos="30" period="180" file="unused.xml"/></additional>', encoding="utf-8")
    expected.write_text('detector_id,begin,end,expected_total\nfield,0,180,10\n', encoding="utf-8")
    result = run_point_detector_demand(net_file=source, route_file=routes, e1_additional_file=loops,
        expected_counts_csv=expected, output_dir=tmp_path / "traffic", end_s=180, sumo_binary=shutil.which("sumo"))
    assert result["healthy"] and result["exact_count_fit"], result
    assert source.read_bytes() == original


@pytest.mark.parametrize("turnaround", [False, True])
def test_missing_directed_connection_is_repaired_from_source_only(turnaround):
    root = _network()
    edge = root.find("edge[@id='connector']")
    edge.set("to", "middle")
    intermediate = ET.SubElement(root, "edge", id="middle", **{"from": "middle", "to": "last"}, type="highway.service")
    ET.SubElement(intermediate, "lane", id="middle_0", index="0", length="10", allow="passenger")
    root.find("connection[@from='connector']").set("to", "middle")
    last = ET.SubElement(root, "edge", id="last", **{"from": "last", "to": "b"}, type="highway.service")
    ET.SubElement(last, "lane", id="last_0", index="0", length="10", allow="passenger")
    ET.SubElement(root, "connection", **{"from": "middle", "to": "last"}, fromLane="0", toLane="0")
    ET.SubElement(root, "connection", **{"from": "last", "to": "main-b"}, fromLane="0", toLane="0")
    if turnaround:
        root.find("connection[@from='connector']").set("dir", "t")
        alternative = ET.SubElement(root, "edge", id="alternative", **{"from": "middle", "to": "last"}, type="highway.service")
        ET.SubElement(alternative, "lane", id="alternative_0", index="0", length="100", allow="passenger")
        for first, target in [("connector", "alternative"), ("alternative", "last")]:
            ET.SubElement(root, "connection", **{"from": first, "to": target}, fromLane="0", toLane="0", dir="s")
    # Explicit entry/exit scope does not demand the reverse trip on a one-way corridor.
    report = select_road_hierarchy(root, required_movements=[("main-a", "main-b")])
    assert report["connection_repairs"]
    assert report["connection_repairs"][0]["source_path"] == ["main-a", "connector", "middle", "last", "main-b"]
    assert report["movements"][0]["detour_ratio"] == 1
    assert report["movements"][0]["added_length_m"] == 0
    assert report["connection_repairs"][0]["source_shortest_path_has_turnaround"] == turnaround
    assert report["connection_repairs"][0]["source_path_without_turnaround_exists"]


def test_signal_removal_due_to_pruning_is_separate_from_retained_control_changes():
    from astra_sumo.core.road.road_hierarchy import _signal_scope_changes
    source = ET.fromstring('''<net>
      <edge id="a" to="removed"/><edge id="b" to="dead"/><edge id="c" to="retained"/>
      <edge id="d" to="changed"/>
      <connection from="a" tl="gone"/><connection from="b" tl="dead-tls"/>
      <connection from="c" tl="retained-tls"/><connection from="d" tl="changed-tls"/>
      </net>''')
    candidate = ET.fromstring('''<net><junction id="dead" type="dead_end"/>
      <junction id="retained" type="priority"/><junction id="changed" type="traffic_light"/></net>''')
    changes = {key: {"source": {"program": "0"}, "candidate": None} for key in ["gone", "dead-tls", "retained-tls", "unknown"]}
    changes["changed-tls"] = {"source": {"program": "0"}, "candidate": {"program": "1"}}
    changes["new"] = {"source": None, "candidate": {"program": "0"}}
    groups = _signal_scope_changes(source, candidate, {"unexpected_changes": changes})
    assert groups == {"removed_with_junction": ["gone"], "removed_at_dead_end": ["dead-tls"],
        "changed_retained": ["changed-tls"], "added": ["new"], "removed_at_retained_junction": ["retained-tls"],
        "unresolved_removed_owner": ["unknown"]}


def test_terminal_side_approaches_do_not_require_an_outside_residential_route():
    root = _network()
    inlet = ET.SubElement(root, "edge", id="side-in", **{"from": "f", "to": "b"}, type="highway.residential")
    ET.SubElement(inlet, "lane", id="side-in_0", index="0", allow="passenger", length="20")
    for first, last in [("side-3", "side-in"), ("side-in", "main-b")]:
        ET.SubElement(root, "connection", **{"from": first, "to": last}, fromLane="0", toLane="0")
    report = select_road_hierarchy(root)
    assert report["excluded_edge_ids"] == ["detector-road", "side-2", "side-3"]
    assert not report["connection_repairs"]
    pairs = {(row["from"], row["to"]) for row in report["movements"]}
    assert {("main-a", "side-1"), ("side-in", "main-b"), ("main-a", "main-b")} <= pairs
    assert ("side-1", "side-in") not in pairs
    explicit = select_road_hierarchy(root, required_movements=[("side-1", "side-in")])
    assert {"side-2", "side-3"} <= set(explicit["selected_edge_ids"])
    assert explicit["connection_repairs"]


def test_unknown_types_remain_visible_and_missing_protected_roads_fail():
    root = _network()
    root.find("edge[@id='side-3']").set("type", "custom.unknown")
    report = select_road_hierarchy(root)
    assert next(row for row in report["roads"] if row["edge_id"] == "side-3")["tier"] == "unknown"
    assert "side-3" in report["selected_edge_ids"]
    with pytest.raises(ValueError, match="protected"):
        select_road_hierarchy(root, protected_way_ids=["999999"])


def test_protection_reasons_keep_study_ways_separate_from_tentative_approaches():
    root = _network()
    root.find("edge[@id='detector-road']").set("id", "123")
    root.find("edge[@id='123']/lane").set("id", "123_0")
    inputs = {"protected_way_ids": ["123"], "protected_edge_ids": ["connector"]}
    original = select_road_hierarchy(root, **inputs)
    annotated = select_road_hierarchy(root, **inputs, protected_edge_evidence={"connector": {
        "basis": "official_motor_approach_correspondence", "mapping_confidences": ["conflict"]}})
    assert annotated["selected_edge_ids"] == original["selected_edge_ids"]
    rows = {row["edge_id"]: row for row in annotated["roads"]}
    assert rows["123"]["protection_evidence"] == [{"basis": "declared_OSM_way", "way_id": "123"}]
    assert rows["connector"]["protection_evidence"][0]["mapping_confidences"] == ["conflict"]
    with pytest.raises(ValueError, match="explicitly protected"):
        select_road_hierarchy(root, **inputs, protected_edge_evidence={"main-b": {"basis": "unbound"}})


@pytest.mark.parametrize("empty", [False, True])
def test_no_effect_does_not_rebuild_or_invent_a_candidate(tmp_path, monkeypatch, empty):
    from astra_sumo.core.road import road_hierarchy
    root = _network()
    if empty:
        for edge in root.findall("edge"):
            edge.set("type", "highway.service")
    source = tmp_path / "source.net.xml"
    ET.ElementTree(root).write(source, encoding="utf-8")
    def forbidden(*args, **kwargs):
        raise AssertionError("No conversion is needed.")
    monkeypatch.setattr(road_hierarchy, "run_command", forbidden)
    report = build_road_hierarchy_variant(net_file=source, output_dir=tmp_path / "out", keep_tier="major" if empty else "local")
    assert report["status"] == "no_effect" and report["native_conversion_count"] == 0
    assert "candidate" not in report and not (tmp_path / "out/selected.net.xml").exists()


@pytest.mark.parametrize("status,returncode", [("fail", 1), ("fail", 0), ("pass", 0)])
def test_failed_native_attempts_keep_partial_files_without_a_candidate(tmp_path, monkeypatch, status, returncode):
    from astra_sumo.core.road import road_hierarchy
    from astra_sumo.core.command_runner import CommandResult
    source = tmp_path / "source.net.xml"
    ET.ElementTree(_network()).write(source, encoding="utf-8")
    digest = file_sha256(source)
    def fail(command, **kwargs):
        Path(command[command.index("--output-file") + 1]).write_text("<net", encoding="utf-8")
        return CommandResult(command=command, cwd=str(kwargs["cwd"]), status=status, returncode=returncode, stderr="Native failure")
    monkeypatch.setattr(road_hierarchy, "run_command", fail)
    report = build_road_hierarchy_variant(net_file=source, output_dir=tmp_path / "out")
    assert report["status"] == "blocked" and report["reason"] == "native_scope_conversion_failed"
    assert "candidate" not in report and len(report["failed_outputs"]) == 1
    assert all(Path(row["path"]).read_text() == "<net" and row["status"] == (
        "invalid_native_output" if status == "pass" else "incomplete_native_output") for row in report["failed_outputs"])
    assert file_sha256(source) == digest


@pytest.mark.parametrize("output", [b"", b"<net><edge id='a'/>", b"<net/><net/>", b"<routes><vehicle id='v'/></routes>"])
def test_native_output_check_reports_what_a_whole_document_parse_reports(tmp_path, monkeypatch, output):
    from astra_sumo.core.road import road_hierarchy
    from astra_sumo.core.command_runner import CommandResult
    source, keep, folder = tmp_path / "source.net.xml", tmp_path / "keep.txt", tmp_path / "out"
    ET.ElementTree(_network()).write(source, encoding="utf-8")
    keep.write_text("main-a\n", encoding="utf-8")
    folder.mkdir()

    def native(command, **kwargs):
        Path(command[command.index("--output-file") + 1]).write_bytes(output)
        return CommandResult(command=command, cwd=str(kwargs["cwd"]), status="pass", returncode=0)

    monkeypatch.setattr(road_hierarchy, "run_command", native)
    conversion = road_hierarchy.keep_selected_edges_natively(source, folder, keep, tmp_path / "candidate.net.xml")
    try:
        expected = None if ET.fromstring(output).tag == "net" else "Native output root is not a SUMO network."
    except ET.ParseError as error:
        expected = str(error)
    assert expected and conversion["attempts"][0]["output"]["status"] == "invalid_native_output"
    assert conversion["attempts"][0]["output"]["error"] == expected
    assert not (tmp_path / "candidate.net.xml").exists()
    (folder / "preload-proposal.net.xml").unlink()  # The streamed check left no open handle.


@pytest.mark.skipif(not shutil.which("netconvert") or not shutil.which("sumo"), reason="SUMO binaries required")
@pytest.mark.parametrize("invalid_controller", [False, True], ids=["valid", "unbound_vehicle_signal"])
def test_native_hierarchy_scope_keeps_protected_turns_and_removes_local_tail(tmp_path, invalid_controller):
    nodes, edges = tmp_path / "nodes.xml", tmp_path / "edges.xml"
    nodes.write_text('<nodes>' + ''.join(f'<node id="{name}" x="{x}" y="{y}"/>' for name, x, y in
        [("w",0,0),("a",100,0),("b",200,0),("e",300,0),("c",100,100),("d",100,200),("f",100,300)]) + '</nodes>', encoding="utf-8")
    definitions = [("1","w","a","primary"),("2","a","b","tertiary"),("3","b","e","primary"),
                   ("4","a","c","residential"),("5","c","d","service"),("6","d","f","service")]
    edges.write_text('<edges>' + ''.join(f'<edge id="{name}" from="{a}" to="{b}" type="highway.{kind}" allow="passenger"/>'
        for name,a,b,kind in definitions) + '</edges>', encoding="utf-8")
    types = tmp_path / "types.xml"
    types.write_text('<types>' + ''.join(f'<type id="highway.{name}" priority="{i}" numLanes="1" speed="13.89"/>'
        for i,name in enumerate(["service","residential","tertiary","primary"])) + '</types>', encoding="utf-8")
    source = tmp_path / "source.net.xml"
    subprocess.run(["netconvert","-n",str(nodes),"-e",str(edges),"-t",str(types),"-o",str(source)],
                   check=True,capture_output=True,timeout=30)
    if invalid_controller:
        tree = ET.parse(source)
        tree.getroot().find("connection").attrib.update(tl="unbound", linkIndex="0")
        tree.write(source, encoding="utf-8", xml_declaration=True)
    digest = file_sha256(source)
    call = subprocess.run([sys.executable, "-m", "astra_sumo.cli", "network", "select-roads", str(source), str(tmp_path / "out"),
        "--protect-way-id", "2", "--netconvert-binary", shutil.which("netconvert"), "--sumo-binary", shutil.which("sumo"), "--json"],
        capture_output=True,text=True,timeout=90)
    report = json.loads(call.stdout)
    if invalid_controller:
        assert call.returncode == 3 and report["status"] == "blocked", report
        assert report["reason"] == "source_has_unresolved_signal_references"
        assert report["native_conversion_count"] == 0 and "candidate" not in report
        assert file_sha256(source) == digest
        return
    assert call.returncode == 0, call.stderr
    assert report["status"] == "measured", report
    assert all(report["checks"].values())
    assert report["source_road_count"] == 6 and report["selected_road_count"] == 4
    plan = json.loads(Path(report["selection_file"]).read_text())
    assert plan["excluded_edge_ids"] == ["5","6"]
    routes = tmp_path / "probe.rou.xml"
    routes.write_text('<routes><vehicle id="through" depart="0"><route edges="1 2 3"/></vehicle>'
        '<vehicle id="side" depart="10"><route edges="1 4"/></vehicle></routes>', encoding="utf-8")
    trips = tmp_path / "trips.xml"
    driven = subprocess.run(["sumo","-n",report["candidate"]["path"],"-r",str(routes),"--end","200",
        "--tripinfo-output",str(trips),"--no-step-log","true"], capture_output=True,text=True,timeout=30)
    assert driven.returncode == 0, driven.stderr
    assert {row.get("id") for row in ET.parse(trips).getroot()} == {"through","side"}
    assert file_sha256(source) == digest


def _town():
    """A main road, a loop of local streets off it, a dead-end street of two pieces and a street further away."""
    root = ET.Element("net", version="1.20")
    places = {"w": (0, 500), "a": (400, 500), "b": (800, 500), "e": (1200, 500), "l1": (400, 700), "l2": (800, 700),
              "d1": (600, 400), "d2": (600, 300), "f1": (400, 1300), "f2": (530, 1300), "f3": (670, 1300),
              "f4": (800, 1300), "n": (0, 0), "x": (1200, 1500)}
    for node, (x, y) in places.items():
        ET.SubElement(root, "junction", id=node, x=str(x), y=str(y))
    roads = [("main-1", "w", "a", "primary", 400), ("main-2", "a", "b", "primary", 400), ("main-3", "b", "e", "primary", 400),
             ("loop-1", "a", "l1", "residential", 200), ("loop-2", "l1", "l2", "residential", 400),
             ("loop-3", "l2", "b", "residential", 200), ("dead-1", "a", "d1", "residential", 220),
             ("dead-2", "d1", "d2", "residential", 100), ("far-1", "l1", "f1", "residential", 600),
             ("far-2", "f1", "f2", "residential", 200), ("far-3", "f2", "f3", "residential", 200),
             ("far-4", "f3", "f4", "residential", 200), ("far-5", "f4", "l2", "residential", 600)]
    for identity, first, last, kind, length in roads:
        edge = ET.SubElement(root, "edge", id=identity, **{"from": first, "to": last}, type=f"highway.{kind}")
        ET.SubElement(edge, "lane", id=identity + "_0", index="0", allow="passenger", length=str(length), shape="0,0 1,0")
    for first, last in [("main-1", "main-2"), ("main-2", "main-3"), ("main-1", "loop-1"), ("loop-1", "loop-2"),
                        ("loop-2", "loop-3"), ("loop-3", "main-3"), ("main-1", "dead-1"), ("dead-1", "dead-2"),
                        ("loop-1", "far-1"), ("far-1", "far-2"), ("far-2", "far-3"), ("far-3", "far-4"),
                        ("far-4", "far-5"), ("far-5", "loop-3")]:
        ET.SubElement(root, "connection", **{"from": first, "to": last}, fromLane="0", toLane="0")
    return root


def test_the_scope_of_the_model_decides_which_streets_stay():
    root = _town()
    before = ET.tostring(root)
    town = select_road_hierarchy(root, scope="town")
    assert town["excluded_edge_ids"] == [] and town["scope"]["left_out_km"] == 0

    corridor = select_road_hierarchy(root, scope="corridor", protected_edge_ids=["main-1", "main-2", "main-3"])
    kept = {row["edge_id"]: row["reasons"] for row in corridor["roads"] if row["selected"]}
    # Only the roads named stay, with the first piece of every street that meets them.
    assert {key for key, reasons in kept.items() if "protected_road" in reasons} == {"main-1", "main-2", "main-3"}
    assert {key for key, reasons in kept.items() if reasons == ["boundary_approach"]} == {"loop-1", "loop-3", "dead-1"}
    assert corridor["scope"]["left_out_km_by_reason"] == {"outside_the_corridor": 2.3}
    assert ET.tostring(root) == before

    with pytest.raises(ValueError, match="corridor needs its roads"):
        select_road_hierarchy(root, scope="corridor")
    with pytest.raises(ValueError, match="town or corridor"):
        select_road_hierarchy(root, scope="village")
    # Without a scope the selection is by tier as before, and says so.
    assert select_road_hierarchy(root)["scope"] is None
