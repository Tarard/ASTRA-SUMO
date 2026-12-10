from pathlib import Path
import xml.etree.ElementTree as ET

from astra_sumo.core.tls.tls_aggregation import (
    build_tls_aggregation_variant,
)


def _command_path(command: list[str], option: str, cwd: Path) -> Path:
    path = Path(command[command.index(option) + 1])
    return path if path.is_absolute() else cwd / path


def test_build_tls_aggregation_variant_sets_one_real_junction_per_tls_cluster(tmp_path: Path) -> None:
    net_file = tmp_path / "candidate.net.xml"
    clusters_file = tmp_path / "tls_clusters.csv"
    net_file.write_text(
        """<net>
  <tlLogic id="tlA" type="actuated" programID="0">
    <phase duration="30" minDur="10" maxDur="60" state="G"/>
  </tlLogic>
  <connection from="src_a" to="src_b" tl="tlA" linkIndex="0"/>
  <connection from="src_c" to="src_d" tl="tlA"/>
</net>""",
        encoding="utf-8",
    )
    clusters_file.write_text(
        "\n".join(
            [
                "cluster_id,tls_ids,tls_count,google_maps_url",
                "G001,tlA;tlB,2,https://maps.example/g1",
                "G002,tlC,1,https://maps.example/g2",
            ]
        ),
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def fake_command_runner(command, **kwargs):
        calls.append(command)
        output_file = _command_path(command, "--output-file", kwargs["cwd"])
        output_file.write_text(
            """<net>
  <junction id="n1" type="traffic_light"/>
  <junction id="n3" type="traffic_light"/>
  <tlLogic id="n1" type="static"/>
  <tlLogic id="n3" type="static"/>
  <connection from="a" to="b" tl="n1" linkIndex="0"/>
  <connection from="e" to="f" tl="n3" linkIndex="0"/>
  <connection from="c" to="d" tl="n1"/>
</net>""",
            encoding="utf-8",
        )
        return {"status": "pass", "returncode": 0, "stdout": "Success.", "stderr": "", "error": ""}

    report = build_tls_aggregation_variant(
        net_file=net_file,
        tls_audit_report={
            "status": "pass",
            "tls_cluster_count": 2,
            "clusters_file": str(clusters_file),
        },
        output_dir=tmp_path / "tls_aggregation",
        prefix="demo_tls",
        command_runner=fake_command_runner,
        controlled_nodes_by_tls_func=lambda _net_file: {
            "tlA": ["n1"],
            "tlB": ["n1", "n2"],
            "tlC": ["n3"],
        },
    )

    assert report["status"] == "pass"
    assert report["claim_status"] == "blocked"
    assert report["tls_aggregation_status"] == "variant_created_for_review"
    assert report["tls_physical_cluster_count"] == 2
    assert report["source_tl_logic_count"] == 1
    assert report["source_actuated_tl_logic_count"] == 1
    assert report["source_tls_phase_count"] == 1
    assert report["source_tls_phase_with_minmax_count"] == 1
    assert report["source_tls_controlled_connection_count"] == 1
    assert report["source_tl_connection_missing_linkindex_count"] == 1
    assert report["tls_program_policy"] == "discard_loaded_programs_rebuild_tls_set"
    assert any("discards loaded tlLogic" in warning for warning in report["warnings"])
    assert report["tls_aggregated_tl_logic_count"] == 2
    assert report["tls_aggregated_traffic_light_junction_count"] == 2
    assert report["tls_aggregated_controlled_connection_count"] == 2
    assert report["tls_aggregated_tl_connection_missing_linkindex_count"] == 1
    assert report["tls_controlled_connection_preservation_status"] == "pass"
    assert report["tls_controlled_connection_regression_count"] == 0
    assert Path(report["tls_aggregation_variant_file"]).is_file()
    assert Path(report["tls_aggregation_plan_file"]).is_file()
    command = calls[0]
    assert "--tls.discard-loaded" in command
    assert command[command.index("--tls.set") + 1] == "n1,n3"
    assert "--tls.rebuild" in command
    assert command[command.index("--tls.join-dist") + 1] == "20"
    assert "--tls.guess-signals" not in command
    assert "--tls.join" in command
    assert command[command.index("--tls.default-type") + 1] == "actuated"
    assert command[command.index("--sumo-net-file") + 1] == str(net_file.resolve())
    assert command[command.index("--output-file") + 1] == "tls_aggregated.net.xml"


def test_build_tls_aggregation_variant_can_enable_bounded_osm_signal_guessing(tmp_path: Path) -> None:
    net_file = tmp_path / "candidate.net.xml"
    clusters_file = tmp_path / "tls_clusters.csv"
    net_file.write_text("<net/>", encoding="utf-8")
    clusters_file.write_text(
        "\n".join(["cluster_id,tls_ids,tls_count,google_maps_url", "G001,tlA,1,https://maps.example/g1"]),
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def fake_command_runner(command, **kwargs):
        calls.append(command)
        _command_path(command, "--output-file", kwargs["cwd"]).write_text(
            """<net>
  <junction id="n1" type="traffic_light"/>
  <edge id=":n1_0" function="internal"><lane id=":n1_0_0" index="0"/></edge>
  <tlLogic id="n1" type="actuated" programID="0"><phase duration="30" state="G"/></tlLogic>
  <connection from="a" to="b" tl="n1" linkIndex="0" via=":n1_0_0"/>
</net>""",
            encoding="utf-8",
        )
        return {"status": "pass", "returncode": 0}

    report = build_tls_aggregation_variant(
        net_file=net_file,
        tls_audit_report={"status": "pass", "tls_cluster_count": 1, "clusters_file": str(clusters_file)},
        output_dir=tmp_path / "tls_aggregation",
        prefix="demo_tls",
        command_runner=fake_command_runner,
        controlled_nodes_by_tls_func=lambda _net_file: {"tlA": ["n1"]},
        tls_guess_signals_dist_m=35.0,
    )

    command = calls[0]
    assert command[command.index("--tls.guess-signals.dist") + 1] == "35"
    assert command.index("--tls.guess-signals") < command.index("--output-file")
    assert report["tls_guess_signals_dist_m"] == 35.0


def test_build_tls_aggregation_variant_demotes_traffic_light_junctions_without_controlled_links(tmp_path: Path) -> None:
    net_file = tmp_path / "candidate.net.xml"
    clusters_file = tmp_path / "tls_clusters.csv"
    net_file.write_text("<net/>", encoding="utf-8")
    clusters_file.write_text(
        "\n".join(["cluster_id,tls_ids,tls_count,google_maps_url", "G001,tlA,1,https://maps.example/g1"]),
        encoding="utf-8",
    )

    def fake_command_runner(command, **kwargs):
        _command_path(command, "--output-file", kwargs["cwd"]).write_text(
            """<net>
  <junction id="kept" type="traffic_light"/>
  <junction id="orphan" type="traffic_light"/>
  <edge id=":kept_0" function="internal"><lane id=":kept_0_0" index="0"/></edge>
  <tlLogic id="kept" type="actuated" programID="0"><phase duration="30" state="G"/></tlLogic>
  <tlLogic id="orphan" type="actuated" programID="0"><phase duration="30" state="G"/></tlLogic>
  <connection from="a" to="b" tl="kept" linkIndex="0" via=":kept_0_0"/>
</net>""",
            encoding="utf-8",
        )
        return {"status": "pass", "returncode": 0}

    report = build_tls_aggregation_variant(
        net_file=net_file,
        tls_audit_report={"status": "pass", "tls_cluster_count": 1, "clusters_file": str(clusters_file)},
        output_dir=tmp_path / "tls_aggregation",
        prefix="demo_tls",
        command_runner=fake_command_runner,
        controlled_nodes_by_tls_func=lambda _net_file: {"tlA": ["kept"]},
    )

    root = ET.parse(report["tls_aggregation_variant_file"]).getroot()

    assert root.find("junction[@id='orphan']").attrib["type"] == "priority"
    assert root.find("tlLogic[@id='orphan']") is None
    assert report["tls_orphan_traffic_light_junction_demoted_count"] == 1
    assert report["tls_uncontrolled_tllogic_removed_count"] == 1
    assert report["tls_aggregated_traffic_light_junction_count"] == 1
    assert report["tls_aggregated_tl_logic_count"] == 1


def test_build_tls_aggregation_variant_deduplicates_representatives_in_tls_set(tmp_path: Path) -> None:
    net_file = tmp_path / "candidate.net.xml"
    clusters_file = tmp_path / "tls_clusters.csv"
    net_file.write_text("<net/>", encoding="utf-8")
    clusters_file.write_text(
        "\n".join(
            [
                "cluster_id,tls_ids,tls_count,google_maps_url",
                "G001,tlA,1,https://maps.example/g1",
                "G002,tlB,1,https://maps.example/g2",
            ]
        ),
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def fake_command_runner(command, **kwargs):
        calls.append(command)
        _command_path(command, "--output-file", kwargs["cwd"]).write_text(
            """<net>
  <junction id="n1" type="traffic_light"/>
  <edge id=":n1_0" function="internal"><lane id=":n1_0_0" index="0"/></edge>
  <tlLogic id="n1" type="actuated" programID="0"><phase duration="30" state="G"/></tlLogic>
  <connection from="a" to="b" tl="n1" linkIndex="0" via=":n1_0_0"/>
</net>""",
            encoding="utf-8",
        )
        return {"status": "pass", "returncode": 0}

    build_tls_aggregation_variant(
        net_file=net_file,
        tls_audit_report={"status": "pass", "tls_cluster_count": 2, "clusters_file": str(clusters_file)},
        output_dir=tmp_path / "tls_aggregation",
        prefix="demo_tls",
        command_runner=fake_command_runner,
        controlled_nodes_by_tls_func=lambda _net_file: {"tlA": ["n1"], "tlB": ["n1"]},
    )

    assert calls[0][calls[0].index("--tls.set") + 1] == "n1"


def test_build_tls_aggregation_variant_prunes_nearby_representatives_before_tls_join(tmp_path: Path) -> None:
    net_file = tmp_path / "candidate.net.xml"
    clusters_file = tmp_path / "tls_clusters.csv"
    net_file.write_text(
        """<net>
  <junction id="n1" x="0" y="0" type="traffic_light"/>
  <junction id="n2" x="30" y="0" type="traffic_light"/>
</net>""",
        encoding="utf-8",
    )
    clusters_file.write_text(
        "\n".join(
            [
                "cluster_id,tls_ids,tls_count,google_maps_url",
                "G001,tlA,1,https://maps.example/g1",
                "G002,tlB,1,https://maps.example/g2",
            ]
        ),
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def fake_command_runner(command, **kwargs):
        calls.append(command)
        _command_path(command, "--output-file", kwargs["cwd"]).write_text(
            """<net>
  <junction id="n1" type="traffic_light"/>
  <edge id=":n1_0" function="internal"><lane id=":n1_0_0" index="0"/></edge>
  <tlLogic id="n1" type="actuated" programID="0"><phase duration="30" state="G"/></tlLogic>
  <connection from="a" to="b" tl="n1" linkIndex="0" via=":n1_0_0"/>
</net>""",
            encoding="utf-8",
        )
        return {"status": "pass", "returncode": 0}

    report = build_tls_aggregation_variant(
        net_file=net_file,
        tls_audit_report={"status": "pass", "tls_cluster_count": 2, "clusters_file": str(clusters_file)},
        output_dir=tmp_path / "tls_aggregation",
        prefix="demo_tls",
        command_runner=fake_command_runner,
        controlled_nodes_by_tls_func=lambda _net_file: {"tlA": ["n1"], "tlB": ["n2"]},
    )

    assert calls[0][calls[0].index("--tls.set") + 1] == "n1"
    assert calls[0][calls[0].index("--tls.join-dist") + 1] == "20"
    assert report["tls_set_representative_count"] == 1
    assert report["tls_set_spatially_pruned_count"] == 1
    assert report["tls_set_spatially_pruned_representatives"] == [
        {"representative_node_id": "n2", "kept_representative_node_id": "n1", "distance_m": 30.0}
    ]


def test_build_tls_aggregation_variant_reports_controlled_connection_regression(tmp_path: Path) -> None:
    net_file = tmp_path / "candidate.net.xml"
    clusters_file = tmp_path / "tls_clusters.csv"
    net_file.write_text(
        """<net>
  <tlLogic id="tlA" type="actuated" programID="0"><phase duration="30" state="GG"/></tlLogic>
  <connection from="a" to="b" tl="tlA" linkIndex="0"/>
  <connection from="c" to="d" tl="tlA" linkIndex="1"/>
</net>""",
        encoding="utf-8",
    )
    clusters_file.write_text(
        "\n".join(["cluster_id,tls_ids,tls_count,google_maps_url", "G001,tlA,1,https://maps.example/g1"]),
        encoding="utf-8",
    )

    def fake_command_runner(command, **kwargs):
        _command_path(command, "--output-file", kwargs["cwd"]).write_text(
            """<net>
  <junction id="n1" type="traffic_light"/>
  <tlLogic id="n1" type="actuated" programID="0"><phase duration="30" state="G"/></tlLogic>
  <connection from="a" to="b" tl="n1" linkIndex="0"/>
</net>""",
            encoding="utf-8",
        )
        return {"status": "pass", "returncode": 0}

    report = build_tls_aggregation_variant(
        net_file=net_file,
        tls_audit_report={"status": "pass", "tls_cluster_count": 1, "clusters_file": str(clusters_file)},
        output_dir=tmp_path / "tls_aggregation",
        prefix="demo_tls",
        command_runner=fake_command_runner,
        controlled_nodes_by_tls_func=lambda _net_file: {"tlA": ["n1"]},
    )

    assert report["tls_controlled_connection_preservation_status"] == "fail"
    assert report["tls_controlled_connection_regression_count"] == 1
    assert any("controlled TLS connections" in warning for warning in report["warnings"])


def test_build_tls_aggregation_variant_preserves_compatible_actuated_program(tmp_path: Path) -> None:
    net_file = tmp_path / "candidate.net.xml"
    clusters_file = tmp_path / "tls_clusters.csv"
    net_file.write_text(
        """<net>
  <tlLogic id="tlA" type="actuated" programID="0" offset="5">
    <phase duration="30" minDur="10" maxDur="60" state="G"/>
  </tlLogic>
</net>""",
        encoding="utf-8",
    )
    clusters_file.write_text(
        "\n".join(["cluster_id,tls_ids,tls_count,google_maps_url", "G001,tlA,1,https://maps.example/g1"]),
        encoding="utf-8",
    )

    def fake_command_runner(command, **kwargs):
        output_file = _command_path(command, "--output-file", kwargs["cwd"])
        output_file.write_text(
            """<net>
  <junction id="n1" type="traffic_light"/>
  <edge id=":n1_0" function="internal"><lane id=":n1_0_0" index="0"/></edge>
  <tlLogic id="n1" type="static" programID="0" offset="0">
    <phase duration="1" state="r"/>
  </tlLogic>
  <connection from="a" to="b" tl="n1" linkIndex="0" via=":n1_0_0"/>
</net>""",
            encoding="utf-8",
        )
        return {"status": "pass", "returncode": 0}

    report = build_tls_aggregation_variant(
        net_file=net_file,
        tls_audit_report={"status": "pass", "tls_cluster_count": 1, "clusters_file": str(clusters_file)},
        output_dir=tmp_path / "tls_aggregation",
        prefix="demo_tls",
        command_runner=fake_command_runner,
        controlled_nodes_by_tls_func=lambda _net_file: {"tlA": ["n1"]},
    )

    root = ET.parse(report["tls_aggregation_variant_file"]).getroot()
    target_tls = root.find("tlLogic[@id='n1']")
    phase = target_tls.find("phase")
    assert report["tls_program_preserved_count"] == 1
    assert report["tls_program_skipped_count"] == 0
    assert target_tls.attrib["type"] == "actuated"
    assert target_tls.attrib["offset"] == "5"
    assert phase.attrib == {"duration": "30", "minDur": "10", "maxDur": "60", "state": "G"}


def test_build_tls_aggregation_variant_resolves_relative_paths(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path("candidate.net.xml").write_text("<net/>", encoding="utf-8")
    Path("clusters.csv").write_text(
        "\n".join(["cluster_id,tls_ids,tls_count,google_maps_url", "G001,tlA,1,https://maps.example/g1"]),
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def fake_command_runner(command, **kwargs):
        calls.append(command)
        assert kwargs["cwd"] == tmp_path / "tls_aggregation"
        _command_path(command, "--output-file", kwargs["cwd"]).write_text("<net/>", encoding="utf-8")
        return {"status": "pass", "returncode": 0}

    report = build_tls_aggregation_variant(
        net_file=Path("candidate.net.xml"),
        tls_audit_report={"status": "pass", "tls_cluster_count": 1, "clusters_file": "clusters.csv"},
        output_dir=Path("tls_aggregation"),
        prefix="demo_tls",
        command_runner=fake_command_runner,
        controlled_nodes_by_tls_func=lambda _net_file: {"tlA": ["n1"]},
    )

    assert report["status"] == "pass"
    assert calls[0][calls[0].index("--sumo-net-file") + 1] == str(tmp_path / "candidate.net.xml")
    assert calls[0][calls[0].index("--output-file") + 1] == "tls_aggregated.net.xml"


def test_build_tls_aggregation_variant_skips_when_no_tls_clusters(tmp_path: Path) -> None:
    net_file = tmp_path / "candidate.net.xml"
    net_file.write_text("<net/>", encoding="utf-8")

    report = build_tls_aggregation_variant(
        net_file=net_file,
        tls_audit_report={"status": "pass", "tls_cluster_count": 0},
        output_dir=tmp_path / "tls_aggregation",
        prefix="demo_tls",
        command_runner=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("should not run netconvert")),
        controlled_nodes_by_tls_func=lambda _net_file: {},
    )

    assert report["status"] == "pass"
    assert report["tls_aggregation_status"] == "not_needed"
    assert report["tls_physical_cluster_count"] == 0
    assert report["tls_aggregation_variant_file"] == ""


def test_build_tls_aggregation_variant_reports_controlled_node_parse_failure(tmp_path: Path) -> None:
    net_file = tmp_path / "candidate.net.xml"
    clusters_file = tmp_path / "tls_clusters.csv"
    net_file.write_text("<net/>", encoding="utf-8")
    clusters_file.write_text(
        "\n".join(["cluster_id,tls_ids,tls_count,google_maps_url", "G001,tlA,1,https://maps.example/g1"]),
        encoding="utf-8",
    )

    report = build_tls_aggregation_variant(
        net_file=net_file,
        tls_audit_report={"status": "pass", "tls_cluster_count": 1, "clusters_file": str(clusters_file)},
        output_dir=tmp_path / "tls_aggregation",
        prefix="demo_tls",
        command_runner=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("should not run netconvert")),
        controlled_nodes_by_tls_func=lambda _net_file: (_ for _ in ()).throw(RuntimeError("bad TLS programs")),
    )

    assert report["status"] == "fail"
    assert report["tls_aggregation_status"] == "failed"
    assert "could not derive TLS-controlled junctions" in report["error"]
    assert report["tls_aggregation_variant_file"] == ""


def test_source_network_controlled_junctions_match_the_sumolib_network_model(signal_network: Path) -> None:
    import sumolib.net
    from astra_sumo.core.tls.tls_aggregation import _read_source_network

    net = sumolib.net.readNet(str(signal_network), withPrograms=True)
    expected = {}
    for tls in net.getTrafficLights():
        node_ids = [tls.getID()] if tls.getID() in net._id2node else []
        for incoming, outgoing, _ in tls.getConnections():
            node_ids += [incoming.getEdge().getToNode().getID(), outgoing.getEdge().getFromNode().getID()]
        expected[tls.getID()] = sorted({node_id for node_id in node_ids if not node_id.startswith(":")})
    source = _read_source_network(signal_network, controlled_nodes=True)
    assert source["controlled_nodes_error"] is None
    assert source["controlled_nodes"] == expected == {"D": ["D"], "joinedS_B_C": ["B", "C"]}
    root = ET.parse(signal_network).getroot()
    assert source["positions"] == {
        junction.get("id"): (float(junction.get("x")), float(junction.get("y")))
        for junction in root.findall("junction") if not junction.get("id").startswith(":")
    }
    assert set(source["tl_logics"]) == {"D", "joinedS_B_C"}
    assert source["counts"]["source_tl_logic_count"] == 2
    assert source["counts"]["source_tls_controlled_connection_count"] == sum(
        1 for connection in root.findall("connection") if connection.get("tl") and connection.get("linkIndex"))


def test_uncontrolled_tls_cleanup_rewrites_the_variant_as_elementtree_writes_it(tmp_path: Path) -> None:
    from astra_sumo.core.tls.tls_aggregation import _demote_uncontrolled_tls_artifacts, _tls_counts

    text = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!-- generated -->\n'
        '<net version="1.20" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n\n'
        '    <location netOffset="0,0"/>\n\n'
        '    <tlLogic id="kept" type="static" programID="0" offset="0">\n'
        '        <phase duration="30" state="G"/>\n    </tlLogic>\n'
        '    <tlLogic id="orphan" type="static" programID="0" offset="0">\n'
        '        <phase duration="30" state="G"/>\n    </tlLogic>\n\n'
        '    <junction id="kept" type="traffic_light" x="0" y="0"><request index="0" response="0" foes="0"/></junction>\n'
        '    <junction id="lonely" type="traffic_light" x="9" y="0"/>\n'
        '    <junction id=":kept_0" type="internal" x="0" y="0"/>\n\n'
        '    <connection from="a" to="b" via=":kept_0_0" tl="kept" linkIndex="0"/>\n'
        '</net>\n'
    )
    variant = tmp_path / "variant.net.xml"
    variant.write_text(text, encoding="utf-8")
    report = _demote_uncontrolled_tls_artifacts(variant)

    tree = ET.ElementTree(ET.fromstring(text.encode("utf-8")))
    root = tree.getroot()
    root.remove(root.find("tlLogic[@id='orphan']"))
    root.find("junction[@id='lonely']").set("type", "priority")
    ET.indent(root, space="    ")
    expected = tmp_path / "expected.net.xml"
    tree.write(expected, encoding="utf-8", xml_declaration=True)
    assert variant.read_bytes() == expected.read_bytes()
    assert report["tls_orphan_traffic_light_junction_demoted_ids"] == ["lonely"]
    assert report["tls_uncontrolled_tllogic_removed_ids"] == ["orphan"]
    assert _tls_counts(variant) == {
        "tls_aggregated_traffic_light_junction_count": 1,
        "tls_aggregated_tl_logic_count": 1,
        "tls_aggregated_controlled_connection_count": 1,
        "tls_aggregated_tl_connection_missing_linkindex_count": 0,
    }


def test_controlled_junctions_are_blocked_for_a_network_sumolib_cannot_load(signal_network: Path, tmp_path: Path) -> None:
    from astra_sumo.core.tls.tls_aggregation import _read_source_network

    broken = tmp_path / "no_speed.net.xml"
    text = signal_network.read_text(encoding="utf-8")
    broken.write_text(text.replace('<lane id="AB_0" index="0" allow="pedestrian" speed="13.89"',
                                   '<lane id="AB_0" index="0" allow="pedestrian"', 1), encoding="utf-8")
    assert broken.read_text(encoding="utf-8") != text
    clusters_file = tmp_path / "tls_clusters.csv"
    clusters_file.write_text("cluster_id,tls_ids,tls_count,google_maps_url\nG001,D,1,https://maps.example/g1\n",
                             encoding="utf-8")

    source = _read_source_network(broken, controlled_nodes=True)
    assert source["controlled_nodes"] is None
    assert repr(source["controlled_nodes_error"]) == "KeyError('speed')"
    assert set(source["tl_logics"]) == {"D", "joinedS_B_C"}
    report = build_tls_aggregation_variant(
        net_file=broken,
        tls_audit_report={"status": "pass", "tls_cluster_count": 1, "clusters_file": str(clusters_file)},
        output_dir=tmp_path / "tls_aggregation",
        prefix="demo_tls",
        command_runner=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("should not run netconvert")),
    )
    assert report["error"] == "could not derive TLS-controlled junctions: KeyError: 'speed'"
    assert report["tls_aggregation_variant_file"] == ""


def test_build_tls_aggregation_variant_repeats_a_netconvert_run_that_crashed(tmp_path: Path) -> None:
    net_file = tmp_path / "candidate.net.xml"
    clusters_file = tmp_path / "tls_clusters.csv"
    net_file.write_text('<net><tlLogic id="tlA" type="static" programID="0"><phase duration="30" state="G"/></tlLogic>'
                        '<connection from="src_a" to="src_b" tl="tlA" linkIndex="0"/></net>', encoding="utf-8")
    clusters_file.write_text("cluster_id,tls_ids,tls_count,google_maps_url\nG001,tlA,1,https://maps.example/g1\n",
                             encoding="utf-8")
    returncodes = iter([-11, 0])  # the first run ends with SIGSEGV, as netconvert 1.27.1 does now and then

    def crashing_once(command, **kwargs):
        returncode = next(returncodes)
        if returncode:
            return {"status": "fail", "returncode": returncode, "stdout": "", "stderr": "", "error": "crashed"}
        _command_path(command, "--output-file", kwargs["cwd"]).write_text(
            '<net><junction id="n1" type="traffic_light"/><tlLogic id="n1" type="static"/>'
            '<connection from="a" to="b" tl="n1" linkIndex="0"/></net>', encoding="utf-8")
        return {"status": "pass", "returncode": 0, "stdout": "Success.", "stderr": "", "error": ""}

    report = build_tls_aggregation_variant(
        net_file=net_file,
        tls_audit_report={"status": "pass", "tls_cluster_count": 1, "clusters_file": str(clusters_file)},
        output_dir=tmp_path / "tls_aggregation",
        command_runner=crashing_once,
        controlled_nodes_by_tls_func=lambda _net_file: {"tlA": ["n1"]},
    )

    assert report["status"] == "pass"
    assert [(row["returncode"], row["retry"]) for row in report["tls_aggregation_crash_retries"]] == [(-11, 1)]
