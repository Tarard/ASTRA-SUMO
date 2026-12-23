import shutil
import subprocess
import xml.etree.ElementTree as ET
from statistics import mean

import pytest

from astra_sumo.core.tls.series import join_series_signals


def _pair(path, *, exit=False, fork=False, length=20, minimum=20):
    """Two turns of one approach, or two feeders of one exit, plus a third, conflicting stream."""
    net = ET.Element("net")
    for edge, node in (("a", "O" if not exit else "J"), ("m", "O" if exit else "J"),
                       ("b", "B"), ("c", "J"), ("d", "D"), ("e", "J"), ("f", "F")):
        road = ET.SubElement(net, "edge", id=edge, to=node)
        ET.SubElement(road, "lane", index="0", length=str(length if edge == "m" else 100), speed="10")

    def link(tl, i, a, b):
        ET.SubElement(net, "connection", tl=tl, linkIndex=str(i), **{"from": a, "to": b}, fromLane="0", toLane="0")

    link("SL_J", 0, *("am" if exit else "mb"))
    link("SL_J", 1, *("cm" if exit else "md"))
    link("SL_J", 2, "e", "f")
    link("joinedS_O", 0, *("mb" if exit else "am"))
    link("joinedS_O", 1, ":O_w0", ":O_c0")
    link("joinedS_O", 2, "bike_in", "bike_out")
    if fork:
        link("joinedS_O", 0, "a", "d")
    main = ET.SubElement(net, "tlLogic", id="SL_J", type="actuated")
    for state in ("Grr", "yrr", "rgr", "ryr", "rrG", "rry"):
        if "y" in state:
            ET.SubElement(main, "phase", state=state, duration="3")
        else:
            ET.SubElement(main, "phase", state=state, duration="25", minDur=str(minimum), maxDur="40")
    outer = ET.SubElement(net, "tlLogic", id="joinedS_O", type="actuated")
    for state, seconds in (("Grr", 15), ("yrr", 3), ("rGG", 6), ("rry", 3), ("rrr", 4)):
        ET.SubElement(outer, "phase", state=state, duration=str(seconds))
    ET.ElementTree(net).write(path)
    return path


def _seconds(logic, bound):
    return [p.get("state") for p in logic for _ in range(int(p.get(bound, p.get("duration"))))]


@pytest.mark.parametrize("exit", [False, True])
def test_one_clock_retains_turns_actuation_and_crossing_clearance(tmp_path, exit):
    source = _pair(tmp_path / "source.xml", exit=exit, length=25)
    original = source.read_bytes()
    target = tmp_path / "joined.xml"
    report = join_series_signals(source, target)
    assert source.read_bytes() == original
    assert report["changed"][0]["junction"] == "SL_J"
    root = ET.parse(target).getroot()
    assert [p.get("id") for p in root.findall("tlLogic")] == ["SL_J"]
    assert {c.get("tl") for c in root.findall("connection")} == {"SL_J"}
    assert sorted(int(c.get("linkIndex")) for c in root.findall("connection")) == list(range(6))
    main, joined = ET.parse(source).find("tlLogic"), root.find("tlLogic")
    assert joined.get("type") == "actuated"
    for bound in ("minDur", "duration", "maxDur"):
        states = _seconds(joined, bound)
        assert [s[:3] for s in states] == _seconds(main, bound)
        if exit:
            # Both feeders, their yellow and at least ceil(25 / 10) seconds of travel.
            for t, s in enumerate(states):
                if s[:2] != "rr":
                    assert all(states[(t + k) % len(states)][3] == "G" for k in range(4))
        else:
            assert all((s[3] == "G") == any(v in "Gg" for v in s[:2]) for s in states)
        assert all(s[3] == "r" or s[4:] == "rr" for s in states)
        crossing = [s[3:] for s in states]
        start = crossing.index("rGG")
        assert crossing[start - 3:start] == ["yrr"] * 3
        assert crossing.count("rGG") >= 6
        stop = crossing.index("rry")
        assert crossing[stop:stop + 7] == ["rry"] * 3 + ["rrr"] * 4
    repeat = tmp_path / "repeat.xml"
    assert join_series_signals(source, repeat) == report
    assert repeat.read_bytes() == target.read_bytes()


def test_only_turns_reachable_from_that_lane_release_it(tmp_path):
    source = tmp_path / "lanes.xml"
    source.write_text("""<net>
        <edge id="a" to="O"><lane index="0" allow="bicycle"/><lane index="1"/><lane index="2"/></edge>
        <edge id="m" to="J"><lane index="0" allow="bicycle"/>
            <lane index="1" length="20"/><lane index="2" length="20"/></edge>
        <edge id="b" to="B"><lane index="0"/></edge><edge id="c" to="C"><lane index="0"/></edge>
        <tlLogic id="J" type="actuated">
            <phase duration="15" minDur="5" maxDur="30" state="Gr"/><phase duration="3" state="yr"/>
            <phase duration="15" minDur="5" maxDur="30" state="rG"/><phase duration="3" state="ry"/>
        </tlLogic>
        <tlLogic id="O" type="actuated">
            <phase duration="15" minDur="5" maxDur="30" state="GGG"/>
            <phase duration="3" state="yyy"/><phase duration="10" state="rrr"/>
        </tlLogic>
        <connection from="a" to="m" fromLane="0" toLane="0" dir="s" tl="O" linkIndex="0"/>
        <connection from="a" to="m" fromLane="2" toLane="2" dir="s" tl="O" linkIndex="2"/>
        <connection from="a" to="m" fromLane="1" toLane="1" dir="s" tl="O" linkIndex="1"/>
        <connection from="m" to="b" fromLane="1" toLane="0" tl="J" linkIndex="0"/>
        <connection from="m" to="c" fromLane="2" toLane="0" tl="J" linkIndex="1"/>
    </net>""")
    target = tmp_path / "joined.xml"
    join_series_signals(source, target)
    # The parallel bicycle lane was released with both cars. Its adjacent through lane still serves it.
    assert [p.get("state") for p in ET.parse(target).findall("tlLogic/phase")] == [
        "GrGGr", "yryyr", "rGrrG", "ryrry"]


@pytest.mark.parametrize(("options", "reason"), [
    ({"fork": True}, "two_junctions"),
    ({"minimum": 5}, "no_room_for_crossing"),
    ({"exit": True, "minimum": 5}, "no_room_for_crossing"),
    ({"length": 25.01}, None),
])
def test_no_change_without_a_safe_pair(tmp_path, options, reason):
    source = _pair(tmp_path / "source.xml", **options)
    target = tmp_path / "candidate.xml"
    report = join_series_signals(source, target)
    assert not report["changed"] and not target.exists()
    assert report["left"] == ([] if reason is None else [
        {"controllers": ["SL_J", "joinedS_O"], "directions": 1, "reason": reason}])


@pytest.mark.skipif(not shutil.which("netconvert") or not shutil.which("sumo"), reason="SUMO required")
def test_sumo_cars_lose_less_time_at_the_two_stop_lines(tmp_path):
    (tmp_path / "nodes.xml").write_text("""<nodes>
        <node id="a" x="-150" y="0"/><node id="o" x="-25" y="0" type="traffic_light"/>
        <node id="j" x="0" y="0" type="traffic_light"/><node id="b" x="150" y="0"/>
        <node id="s" x="0" y="-150"/><node id="n" x="0" y="150"/></nodes>""")
    (tmp_path / "edges.xml").write_text("""<edges>
        <edge id="a" from="a" to="o" speed="10"/><edge id="m" from="o" to="j" speed="10"/>
        <edge id="b" from="j" to="b" speed="10"/><edge id="s" from="s" to="j" speed="10"/>
        <edge id="n" from="j" to="n" speed="10"/></edges>""")
    # Two independent actuated clocks start in antiphase. No changes to demand or junction timing.
    (tmp_path / "programs.xml").write_text("""<tlLogics>
        <tlLogic id="o" type="actuated" programID="0" offset="0">
          <phase duration="15" state="G" minDur="15" maxDur="30"/>
          <phase duration="3" state="y"/><phase duration="18" state="r"/></tlLogic>
        <tlLogic id="j" type="actuated" programID="0" offset="0">
          <phase duration="15" state="GGrr" minDur="15" maxDur="30"/><phase duration="3" state="yyrr"/>
          <phase duration="15" state="rrGG" minDur="15" maxDur="30"/><phase duration="3" state="rryy"/>
        </tlLogic></tlLogics>""")
    (tmp_path / "routes.xml").write_text('<routes><flow id="cars" begin="0" end="150" period="5">'
                                        '<route edges="a m b"/></flow></routes>')
    source, joined = tmp_path / "source.net.xml", tmp_path / "joined.net.xml"
    subprocess.run(["netconvert", "-n", "nodes.xml", "-e", "edges.xml", "-i", "programs.xml", "-o", source,
                    "--tls.default-type", "actuated"], cwd=tmp_path, check=True)
    join_series_signals(source, joined)

    def loss(net):
        trips = net.with_suffix(".trips.xml")
        run = subprocess.run(["sumo", "-n", net, "-r", "routes.xml", "--end", "300", "--no-step-log",
                              "--tripinfo-output", trips], cwd=tmp_path, capture_output=True, text=True, check=True)
        assert "teleport" not in run.stderr.lower()
        records = ET.parse(trips).findall("tripinfo")
        assert len(records) == 30
        return mean(float(t.get("timeLoss")) for t in records)

    before, after = loss(source), loss(joined)
    assert after < 0.8 * before, (before, after)


@pytest.mark.skipif(not shutil.which("netconvert"), reason="netconvert required")
def test_build_returns_the_joined_network_and_names_the_pair(tmp_path):
    import json
    from pathlib import Path

    from astra_sumo.core.osm_network import build_osm_network

    osm = tmp_path / "road.osm.xml"
    osm.write_text("""<osm version="0.6">
        <node id="1" lat="51" lon="13.7000"/>
        <node id="2" lat="51" lon="13.7017"><tag k="highway" v="traffic_signals"/></node>
        <node id="3" lat="51" lon="13.7020"><tag k="highway" v="traffic_signals"/></node>
        <node id="4" lat="51" lon="13.7040"/>
        <node id="5" lat="50.999" lon="13.7020"/><node id="6" lat="51.001" lon="13.7020"/>
        <way id="10"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/>
          <tag k="highway" v="secondary"/><tag k="oneway" v="yes"/></way>
        <way id="11"><nd ref="5"/><nd ref="3"/><nd ref="6"/>
          <tag k="highway" v="secondary"/><tag k="oneway" v="yes"/></way></osm>""")
    report = build_osm_network(bbox="13.69,50.99,13.71,51.01", source_osm_path=osm, output_dir=tmp_path / "build",
                               prefix="mini", tls_join_distance_m=1)
    assert report["status"] == "pass"
    manifest = json.loads(Path(report["build_manifest_file"]).read_text(encoding="utf-8"))
    assert report["series_signals"] == manifest["series_signals"]
    assert report["series_signals"]["changed"][0]["controllers"] == ["2", "3"]
    assert [p.get("id") for p in ET.parse(report["net_file"]).findall("tlLogic")] == ["3"]
