"""Property tests of the OSM build (core/osm_network.py): one property per bug the build fixed."""
from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import xml.etree.ElementTree as ET
from importlib.util import find_spec
from pathlib import Path
from unittest import mock

import pytest
from hypothesis import given, settings, strategies as st

from astra_sumo.core import osm_network
from astra_sumo.core.command_runner import CommandResult

_CRASH_CODES = sorted(osm_network._CRASH_RETURN_CODES)
_RETURN_CODES = st.one_of(
    st.sampled_from(_CRASH_CODES), st.none(),
    st.integers(-20, 300).filter(lambda code: code not in osm_network._CRASH_RETURN_CODES))


@given(st.lists(_RETURN_CODES, min_size=osm_network._CRASH_RETRIES + 2, max_size=6), st.booleans(),
       st.lists(st.text("abc-./", min_size=1, max_size=6), min_size=1, max_size=6))
def test_a_crashed_command_is_repeated_until_the_first_run_that_did_not_crash(codes, as_object, command) -> None:
    """fac66786, dad6b69f, log 2026-12-03: a run that ends with a crash code (Windows or a signal on Linux) is run
    again with the same arguments, at most _CRASH_RETRIES times; the first result that is no crash is returned as
    it is, an ordinary failure is never repeated, and every repeat is recorded with its number and return code."""
    calls = []

    def runner(called, **kwargs):
        calls.append((list(called), kwargs))
        code = codes[len(calls) - 1]
        if as_object:
            return CommandResult(command=list(called), cwd=".", status="pass" if code == 0 else "fail", returncode=code)
        return {"returncode": code}

    record: list[dict] = []
    result = osm_network._retrying_crashed_commands(runner, record)(command, cwd="x", timeout_seconds=3.0)
    leading_crashes = next(index for index, code in enumerate([*codes, 0]) if code not in osm_network._CRASH_RETURN_CODES)
    runs = min(leading_crashes, osm_network._CRASH_RETRIES) + 1
    assert calls == [(command, {"cwd": "x", "timeout_seconds": 3.0})] * runs
    assert osm_network._result_to_dict(result)["returncode"] == codes[runs - 1]
    assert isinstance(result, CommandResult) == as_object
    assert record == [{"command": command[:3], "returncode": codes[index], "retry": index + 1}
                      for index in range(runs - 1)]


_PROFILES = st.one_of(
    st.sampled_from([(None, None), ("vehicle_core", None), ("default", None), ("reference_visual_detail", None),
                     ("reference-matched-visual-detail", None), ("multimodal", None)]),
    st.tuples(st.just("multimodal"), st.lists(st.sampled_from(sorted(osm_network.MULTIMODAL_MODE_OPTIONS)),
                                               min_size=1, max_size=3)))


@given(_PROFILES)
def test_every_profile_names_the_signal_program_type_once(profile) -> None:
    """9d87bce3, log 2026-12-10 actuated signal programs: whatever the profile adds, its options together with
    _signal_program_options name the program type exactly once, and that type is _SIGNAL_PROGRAM_TYPE (actuated)."""
    name, modes = profile
    options = osm_network._netconvert_profile_options(name, modes)
    together = [*options, *osm_network._signal_program_options(options)]
    assert together.count("--tls.default-type") == 1
    assert together[together.index("--tls.default-type") + 1] == osm_network._SIGNAL_PROGRAM_TYPE == "actuated"


def _respell(draw, text: str) -> str:
    """``text`` with random case and blanks around it."""
    cased = "".join(char.upper() if draw(st.booleans()) else char for char in text)
    return draw(st.sampled_from(["", " ", "\t"])) + cased + draw(st.sampled_from(["", " ", "  "]))


@st.composite
def _mode_requests(draw):
    modes = draw(st.lists(st.sampled_from(sorted(osm_network.MULTIMODAL_MODE_OPTIONS)), min_size=1, max_size=4))
    spelled = [_respell(draw, mode) for mode in modes] + draw(st.lists(st.sampled_from(["", "  "]), max_size=2))
    spelled = draw(st.permutations(spelled))
    return modes, (",".join(spelled) if draw(st.booleans()) else list(spelled))


@given(_mode_requests(), st.sampled_from(["multimodal", "Multimodal", " MULTIMODAL "]))
def test_multimodal_options_are_the_lane_options_of_the_requested_modes(request, profile) -> None:
    """8fe7703c, 56c43d55: the multimodal profile adds exactly the lane options of the requested modes, whatever
    their order, case, repeats or form (list or comma text), and never a signal option, a sidewalk guess or a type
    map: the signal groups come from the vehicle-road build, not from the master."""
    modes, spelled = request
    resolved = osm_network._multimodal_modes("multimodal", spelled)
    assert resolved == sorted(set(modes))
    options = osm_network._netconvert_profile_options(profile, spelled)
    assert options == [option for mode in resolved for option in osm_network.MULTIMODAL_MODE_OPTIONS[mode]]
    assert not [option for option in options if option.startswith(("--tls.", "--sidewalks.guess", "--type-files"))]


@given(st.sampled_from(["vehicle_core", "default", "reference_visual_detail", "multimodal"]),
       st.lists(st.sampled_from(["bicycle", "pedestrian", "bus", "rail", " "]), max_size=3))
def test_modes_are_refused_unless_the_multimodal_profile_knows_them(profile, modes) -> None:
    """8fe7703c: modes are only read by the multimodal profile, which needs one or more of the known modes; every
    other request ends in a ValueError before any netconvert option is made."""
    normalized = osm_network._normalized_netconvert_profile(profile)
    named = {mode.strip() for mode in modes if mode.strip()}
    valid = (not named if normalized != "multimodal"
             else bool(named) and named <= set(osm_network.MULTIMODAL_MODE_OPTIONS))
    if valid:
        assert osm_network._multimodal_modes(normalized, modes) == sorted(named)
    else:
        with pytest.raises(ValueError):
            osm_network._multimodal_modes(normalized, modes)


_SIDE_WORDS = {"right": "right", "right-hand": "right", "rht": "right", "left": "left", "left-hand": "left",
               "lht": "left"}


@given(st.data())
def test_the_left_hand_flag_follows_the_traffic_side(data) -> None:
    """1078c14b: netconvert gets --lefthand exactly when the side is left, however the side is spelled; a word that
    names no side is refused instead of being built right-hand."""
    word = data.draw(st.sampled_from(sorted(_SIDE_WORDS)))
    spelled = _respell(data.draw, word.replace("-", data.draw(st.sampled_from(["-", "_"]))))
    side, options = osm_network._traffic_side_options(spelled)
    assert side == _SIDE_WORDS[word] and options == (["--lefthand"] if side == "left" else [])
    other = data.draw(st.text("abcdefghilrt-_ ", max_size=8))
    if other.strip().lower().replace("_", "-") not in _SIDE_WORDS:
        with pytest.raises(ValueError):
            osm_network._traffic_side_options(other)


@given(st.booleans(), st.booleans(), st.booleans(), st.booleans(), st.sampled_from(["bin", "Scripts"]))
@settings(max_examples=32)
def test_type_maps_are_found_next_to_the_binary_when_no_sumo_home_is_set(
    explicit, in_environment, beside_data, beside_share, bin_name,
) -> None:
    """a1985f19: the OSM type maps come from the given sumo_home, else from SUMO_HOME, else from the installation
    the netconvert binary sits in (data/typemap, then share/sumo/data/typemap), else from the sumo package; a
    missing SUMO_HOME alone is no error."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        binary = root / "install" / bin_name / "netconvert"
        binary.parent.mkdir(parents=True)
        binary.write_text("", encoding="utf-8")
        beside = [root / "install" / "data" / "typemap", root / "install" / "share" / "sumo" / "data" / "typemap"]
        for wanted, directory in zip((beside_data, beside_share), beside):
            if wanted:
                directory.mkdir(parents=True)
        with mock.patch.dict(os.environ):
            os.environ.pop("SUMO_HOME", None)
            if in_environment:
                os.environ["SUMO_HOME"] = str(root / "environment home")
            package = find_spec("sumo")
            packaged = Path(package.origin).parent / "data" / "typemap" if package and package.origin else None
            expected = (root / "given home" / "data" / "typemap" if explicit
                        else root / "environment home" / "data" / "typemap" if in_environment
                        else next((directory for directory in beside if directory.is_dir()), None)
                        or (packaged if packaged is not None and packaged.is_dir() else None))
            given_home = root / "given home" if explicit else None
            if expected is None:
                with pytest.raises(ValueError):
                    osm_network._sumo_typemap_directory(str(binary), given_home)
            else:
                assert osm_network._sumo_typemap_directory(str(binary), given_home) == expected


@given(st.booleans(), st.booleans(), st.lists(st.binary(max_size=20), min_size=3, max_size=3))
@settings(max_examples=25)
def test_visual_type_maps_are_listed_in_order_and_a_second_installation_is_reported(
    explicit, beside_binary, contents,
) -> None:
    """59915ec9: the visual profile loads the three SUMO type maps of one directory in a fixed order, then its own
    service map, and warns exactly when that directory is not the one of the binary's installation."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        binary = root / "install" / "bin" / "netconvert"
        binary.parent.mkdir(parents=True)
        binary.write_text("", encoding="utf-8")
        homes = [root / "given"] * explicit + [root / "install"] * beside_binary
        for home in homes:
            (home / "data" / "typemap").mkdir(parents=True)
            for name, payload in zip(osm_network.REFERENCE_VISUAL_SUMO_TYPEMAPS, contents):
                (home / "data" / "typemap" / name).write_bytes(payload)
        if not homes:
            return
        with mock.patch.dict(os.environ):
            os.environ.pop("SUMO_HOME", None)
            options, warnings = osm_network._reference_visual_type_options(
                root, root / "logs", "demo", explicit_sumo_home=root / "given" if explicit else None,
                netconvert_binary=str(binary))
        flag, listed = options
        files = [root / name for name in listed.split(",")]
        assert flag == "--type-files" and [path.name for path in files[:3]] == list(osm_network.REFERENCE_VISUAL_SUMO_TYPEMAPS)
        assert {path.parent for path in files[:3]} == {homes[0] / "data" / "typemap"}
        assert [path.read_bytes() for path in files[:3]] == contents and files[3].parent == root / "logs"
        assert len(warnings) == int(explicit and beside_binary)


_TAG_CHOICES = {
    "highway": [None, "traffic_signals", "crossing", "stop"],
    "traffic_signals": [None, "signal", "crossing", "pedestrian_crossing", "cyclist_crossing", "hawk;signal",
                        "traffic_lights"],
    "crossing": [None, "traffic_signals", "traffic_signals;marked", "marked", "no", "uncontrolled"],
    "crossing:signals": [None, "yes", "no"],
    "traffic_signals:direction": [None, "forward", "backward"],
}
_SIGNAL_TAGS = st.fixed_dictionaries({key: st.sampled_from(values) for key, values in _TAG_CHOICES.items()}).map(
    lambda tags: {key: value for key, value in tags.items() if value is not None})


def _crossing_signal_by_the_rule(tags: dict[str, str], road_neighbours: int) -> bool:
    """The rule of fe869db3 read slowly: highway=crossing anywhere; off a junction a crossing-only signal value,
    or a signal-marked crossing that is not a stop line with a direction."""
    if tags.get("highway") == "crossing":
        return True
    if road_neighbours > 2:
        return False
    values = {value.strip() for value in tags.get("traffic_signals", "").split(";")}
    if values & {"crossing", "pedestrian_crossing", "cyclist_crossing", "hawk"}:
        return True
    marked = "traffic_signals" in tags.get("crossing", "").split(";") or tags.get("crossing:signals") == "yes"
    stop_line = tags.get("highway") == "traffic_signals" and "traffic_signals:direction" in tags
    return marked and not stop_line


@given(_SIGNAL_TAGS, st.integers(0, 6), st.randoms(use_true_random=False))
def test_crossing_signals_are_told_from_junction_signals_by_tags_and_neighbours(tags, road_neighbours, random) -> None:
    """fe869db3, 1078c14b: a signal node serves a crossing by its tags and its neighbour count on the vehicle
    roads as the rule says; on a junction (three or more neighbours) only highway=crossing does, every crossing
    signal carries a crossing, and the order and spacing of ';' lists do not matter."""
    found = osm_network._is_crossing_signal(tags, road_neighbours)
    assert found is _crossing_signal_by_the_rule(tags, road_neighbours)
    assert found == osm_network._is_crossing_signal(tags, min(road_neighbours, 2) if road_neighbours <= 2 else 9)
    if road_neighbours > 2:
        assert found == (tags.get("highway") == "crossing")
    if found:
        assert osm_network._carries_crossing(tags)
    shuffled = dict(tags)
    for key in ("traffic_signals", "crossing"):
        if key in tags:
            values = tags[key].split(";")
            random.shuffle(values)
            shuffled[key] = " ; ".join(values)
    assert osm_network._is_crossing_signal(shuffled, road_neighbours) == found
    assert osm_network._carries_crossing(shuffled) == osm_network._carries_crossing(tags)


@st.composite
def _node_rows(draw):
    nodes = [str(number) for number in draw(st.lists(st.integers(1, 30), unique=True, min_size=1, max_size=12))]
    patched = [(node, draw(st.sampled_from(["traffic_light", "traffic_light_right_on_red"])),
                draw(st.sampled_from(["joinedS_a", "joinedS_b", "joinedS_c"])))
               for node in nodes if draw(st.booleans())]
    centre_of = {node: draw(st.sampled_from([None, None, "SL_1", "SL_2"])) for node in nodes}
    centres = [{"tl": tl, "nodes": [node for node in nodes if centre_of[node] == tl]} for tl in ("SL_1", "SL_2")]
    demoted = [node for node in nodes if draw(st.integers(0, 3)) == 0]
    return patched, [row for row in centres if row["nodes"]], demoted


@given(_node_rows())
def test_signal_node_rows_give_each_node_one_role_and_dissolve_groups_left_with_one_member(case) -> None:
    """32e49ede, 6b76cd3d: in the node file a node has one row; a node that serves a stop-line centre carries the
    centre's controller, a demoted node is a priority node, and a joined group keeps its id only while two or more
    of its members are left; a group left with fewer is reported as dissolved and writes no row."""
    patched, centres, demoted = case
    rows, dissolved = osm_network._signal_node_rows(patched, centres, demoted)
    assert len({node for node, _, _ in rows}) == len(rows)
    by_node = {node: (node_type, tl) for node, node_type, tl in rows}
    centre_nodes = {node: row["tl"] for row in centres for node in row["nodes"]}
    for node, tl in centre_nodes.items():
        assert by_node[node] == ("traffic_light", tl)
    for node in set(demoted) - set(centre_nodes):
        assert by_node[node] == ("priority", None)
    left: dict[str, list[tuple[str, str]]] = {}
    for node, node_type, tl in patched:
        if node not in centre_nodes and node not in demoted:
            left.setdefault(tl, []).append((node, node_type))
    for tl in {tl for _, _, tl in patched}:
        members = left.get(tl, [])
        written = [(node, node_type) for node, node_type, row_tl in rows if row_tl == tl]
        assert written == (members if len(members) > 1 else [])
        assert (tl in dissolved) == (len(members) < 2)
    assert dissolved == sorted(dissolved) and set(by_node) <= {node for node, _, _ in patched} | set(centre_nodes) | set(demoted)


@st.composite
def _series_cases(draw):
    nodes = [str(number) for number in range(1, 9)]
    neighbours = {node: {f"{node}n{index}" for index in range(draw(st.integers(0, 4)))} for node in nodes}
    traps = [{"upstream_node": draw(st.sampled_from(nodes)), "downstream_node": draw(st.sampled_from(nodes)),
              "upstream_lane": f"up{index}", "downstream_lane": f"down{index}"}
             for index in range(draw(st.integers(0, 8)))]
    source = set(draw(st.lists(st.sampled_from(nodes), max_size=8)))
    centre = set(draw(st.lists(st.sampled_from(nodes), max_size=3)))
    return neighbours, traps, source, centre


@given(_series_cases(), st.randoms(use_true_random=False))
def test_a_series_trap_demotes_one_stop_line_signal_and_never_a_junction_or_a_centre(case, random) -> None:
    """32e49ede, 97697378: for each pair of signals in series one node is demoted, the downstream one when both
    can be; a centre node, a junction (three or more road neighbours) and a node that is not in the source OSM are
    never demoted, and a trap without a node to demote is reported. The answer does not depend on the trap order."""
    neighbours, traps, source, centre = case
    graph = osm_network._PlainRoadGraph({}, {}, {}, neighbours, {}, {})
    demoted, unresolved = osm_network._series_demotions(graph, traps, source_nodes=source, centre_nodes=centre)

    def can_go(node: str) -> bool:
        return node in source and node not in centre and len(neighbours[node]) <= 2

    expected = set()
    for trap in traps:
        if can_go(trap["downstream_node"]):
            expected.add(trap["downstream_node"])
        elif can_go(trap["upstream_node"]):
            expected.add(trap["upstream_node"])
    assert set(demoted) == expected and len(set(demoted)) == len(demoted)
    assert demoted == sorted(demoted, key=osm_network._node_order)
    assert unresolved == [trap for trap in traps
                          if not can_go(trap["downstream_node"]) and not can_go(trap["upstream_node"])]
    shuffled = list(traps)
    random.shuffle(shuffled)
    assert osm_network._series_demotions(graph, shuffled, source_nodes=source, centre_nodes=centre)[0] == demoted


_PHASES = st.lists(st.tuples(st.integers(1, 15), st.sampled_from("GgryGr")), min_size=1, max_size=4)


def _series_net(gap_m: float, up, down, up_offset: int, down_offset: int) -> str:
    """Signal ``up`` at node 15 and signal ``down`` at node 1, ``gap_m`` of one lane between their stop lines."""
    def program(name: str, phases, offset: int) -> str:
        rows = "".join(f'<phase duration="{duration}" state="{state}"/>' for duration, state in phases)
        return f'<tlLogic id="{name}" type="static" programID="0" offset="{offset}">{rows}</tlLogic>'

    return ('<net><edge id="5_15" from="5" to="15"><lane id="5_15_0" length="100"/></edge>'
            f'<edge id="15_1" from="15" to="1"><lane id="15_1_0" length="{gap_m}"/></edge>'
            '<edge id="1_12" from="1" to="12"><lane id="1_12_0" length="50"/></edge>'
            + program("up", up, up_offset) + program("down", down, down_offset)
            + '<connection from="5_15" to="15_1" fromLane="0" toLane="0" tl="up" linkIndex="0"/>'
            '<connection from="15_1" to="1_12" fromLane="0" toLane="0" tl="down" linkIndex="0"/></net>')


@given(st.sampled_from([0.2, 5.0, 7.5, 11.0, 14.9, 15.0, 16.0]), _PHASES, _PHASES, st.integers(0, 30),
       st.integers(0, 30), st.integers(0, 60))
@settings(max_examples=150)
def test_signals_in_series_are_a_trap_when_they_share_under_half_of_the_shorter_green(
    gap_m, up, down, up_offset, down_offset, shift,
) -> None:
    """32e49ede, 97697378: two controllers with less than _SERIES_STORAGE_M (two cars) between their stop lines
    are a pair; the pair is a trap exactly when both turn green and are green together for less than half of the
    shorter green, counted second by second over both cycles. Moving both programs by the same time changes
    nothing, a signal is never in a trap with a copy of itself, and the net file is only read."""
    def traps(*offsets: int) -> dict:
        with tempfile.TemporaryDirectory() as folder:
            net = Path(folder) / "master.net.xml"
            net.write_text(_series_net(gap_m, up, down, *offsets), encoding="utf-8")
            before = net.read_bytes()
            found = osm_network._series_signal_traps(net)
            assert net.read_bytes() == before
            return found

    found = traps(up_offset, down_offset)
    assert found["pair_count"] == int(gap_m < 15.0)
    up_seconds = [state in "Gg" for duration, state in up for _ in range(duration)]
    down_seconds = [state in "Gg" for duration, state in down for _ in range(duration)]
    horizon = math.lcm(len(up_seconds), len(down_seconds))
    pairs = [(up_seconds[(second - up_offset) % len(up_seconds)], down_seconds[(second - down_offset) % len(down_seconds)])
             for second in range(horizon)]
    shorter = min(sum(a for a, _ in pairs), sum(b for _, b in pairs))
    common = sum(a and b for a, b in pairs)
    trapped = found["pair_count"] == 1 and shorter > 0 and 2 * common < shorter
    assert found["trap_count"] == int(trapped)
    if trapped:
        assert (found["traps"][0]["common_green_s"], found["traps"][0]["storage_m"]) == (common, gap_m)
        assert (found["traps"][0]["upstream_node"], found["traps"][0]["downstream_node"]) == ("15", "1")
    assert traps(up_offset + shift, down_offset + shift)["trap_count"] == found["trap_count"]
    with tempfile.TemporaryDirectory() as folder:
        net = Path(folder) / "master.net.xml"
        net.write_text(_series_net(gap_m, up, up, up_offset, up_offset), encoding="utf-8")
        assert osm_network._series_signal_traps(net)["trap_count"] == 0


_WIDTHS = st.sampled_from([None, 1.2, 1.75, 2.49, 2.5, 2.51, 3.0, 3.2])
_PERMISSIONS = st.sampled_from([
    {}, {}, {"allow": "passenger"}, {"allow": "bus passenger taxi"}, {"allow": "pedestrian"}, {"allow": "bicycle"},
    {"allow": "all"}, {"disallow": "passenger"}, {"disallow": "pedestrian bicycle"}, {"disallow": "all"},
    {"disallow": "tram rail_urban"}])


@st.composite
def _lane_nets(draw):
    edges = []
    for number in range(draw(st.integers(1, 5))):
        function = draw(st.sampled_from([None, None, None, "internal", "crossing", "walkingarea"]))
        lanes = [(draw(_WIDTHS), draw(_PERMISSIONS)) for _ in range(draw(st.integers(1, 3)))]
        edges.append((f"e{number}", function, draw(_WIDTHS), draw(_PERMISSIONS), lanes))
    return edges


def _lane_net_xml(edges, widened: dict | None = None) -> str:
    root = ET.Element("net")
    for edge_id, function, width, permissions, lanes in edges:
        edge = ET.SubElement(root, "edge", {"id": edge_id, **({"function": function} if function else {}),
                                            **({"width": str(width)} if width is not None else {}), **permissions})
        for index, (lane_width, lane_permissions) in enumerate(lanes):
            lane_width = (widened or {}).get((edge_id, index), lane_width)
            ET.SubElement(edge, "lane", {"id": f"{edge_id}_{index}", "index": str(index), **lane_permissions,
                                         **({"width": str(lane_width)} if lane_width is not None else {})})
    return ET.tostring(root, encoding="unicode")


def _open_to_passenger(permissions: dict[str, str]) -> bool:
    if "allow" in permissions:
        return bool({"passenger", "all"} & set(permissions["allow"].split()))
    return not {"passenger", "all"} & set(permissions.get("disallow", "").split())


@given(_lane_nets())
@settings(max_examples=60)
def test_only_narrow_passenger_lanes_are_widened_and_a_second_pass_finds_none(edges) -> None:
    """cfb8412a: the lane-width patch names exactly the lanes of normal edges that passenger cars may use and that
    are narrower than 2.5 m (width of the lane, else of the edge, else SUMO's 3.2 m), and sets them to 2.5 m: no
    lane gets narrower, lanes of other classes and internal lanes are left out, and a net with the patch applied
    has no narrow lane left. The net file is only read."""
    limit = osm_network._MIN_PASSENGER_LANE_WIDTH_M
    expected: dict[str, list[tuple[int, float]]] = {}
    for edge_id, function, width, permissions, lanes in edges:
        for index, (lane_width, lane_permissions) in enumerate(lanes):
            effective = lane_width if lane_width is not None else width if width is not None else 3.2
            if function is None and effective < limit and _open_to_passenger(lane_permissions or permissions):
                expected.setdefault(edge_id, []).append((index, effective))
    with tempfile.TemporaryDirectory() as folder:
        net, patch = Path(folder) / "master.net.xml", Path(folder) / "widths.edg.xml"
        net.write_text(_lane_net_xml(edges), encoding="utf-8")
        before = net.read_bytes()
        narrow = osm_network._narrow_passenger_lanes(net, limit)
        assert narrow == expected and net.read_bytes() == before
        osm_network._write_lane_width_patch(patch, narrow)
        patched = {(edge.get("id"), int(lane.get("index"))): float(lane.get("width"))
                   for edge in ET.parse(patch).getroot() for lane in edge}
        assert set(patched) == {(edge_id, index) for edge_id, lanes in expected.items() for index, _ in lanes}
        assert set(patched.values()) <= {limit}
        assert [edge.get("id") for edge in ET.parse(patch).getroot()] == sorted(expected)
        net.write_text(_lane_net_xml(edges, patched), encoding="utf-8")
        assert osm_network._narrow_passenger_lanes(net, limit) == {}


@st.composite
def _turn_patches(draw):
    edges = [f"e{index}" for index in range(5)]
    restored = {edge: draw(st.lists(st.tuples(st.integers(0, 2), st.sampled_from(edges), st.integers(0, 2)),
                                    unique=True, min_size=1, max_size=4))
                for edge in draw(st.lists(st.sampled_from(edges), unique=True, max_size=4))}
    deletions = {f"cluster_{index}": [{"restriction": str(index), "from": draw(st.sampled_from(edges)),
                                       "to": draw(st.sampled_from(edges))}
                                      for _ in range(draw(st.integers(1, 3)))]
                 for index in range(draw(st.integers(0, 3)))}
    return restored, deletions


@given(_turn_patches())
@settings(max_examples=60)
def test_the_turn_patch_states_the_restored_connections_without_a_forbidden_turn(case) -> None:
    """ebecea41, 9c8b45ff: the connection file the master loads states every connection restored to a dead lane,
    once, except the turns a kept join must not open; it holds no <delete> row (a deletion does not hold at a joined
    junction, the plain finish takes those turns out)."""
    restored, deletions = case
    banned = {(row["from"], row["to"]) for rows in deletions.values() for row in rows}
    with tempfile.TemporaryDirectory() as folder:
        patch = Path(folder) / "turns.con.xml"
        osm_network._write_turn_patch(patch, deletions, restored)
        root = ET.parse(patch).getroot()
    assert root.tag == "connections" and {element.tag for element in root} <= {"connection"}
    written = [(row.get("from"), int(row.get("fromLane")), row.get("to"), int(row.get("toLane"))) for row in root]
    assert written == [(edge, from_lane, to_edge, to_lane) for edge, rows in sorted(restored.items())
                       for from_lane, to_edge, to_lane in rows if (edge, to_edge) not in banned]
    assert not banned & {(start, end) for start, _, end, _ in written}


@st.composite
def _node_files(draw):
    names = [str(number) for number in range(1, 13)]
    rows = [(node, draw(st.sampled_from(["traffic_light", "priority", "traffic_light_right_on_red"])),
             draw(st.sampled_from([None, "joinedS_1_2", "SL_3"])))
            for node in draw(st.lists(st.sampled_from(names), unique=True, max_size=6))]
    joins = draw(st.lists(st.lists(st.sampled_from(names), unique=True, min_size=2, max_size=4), max_size=4,
                          unique_by=lambda group: tuple(sorted(group))))
    positions = {tuple(sorted(group)): (draw(st.integers(-10**6, 10**6)) / 8, draw(st.integers(0, 10**7)) / 8)
                 for group in joins if draw(st.booleans())}
    return rows, joins, positions


@given(_node_files())
@settings(max_examples=60)
def test_the_signal_node_file_reads_back_as_written_and_a_placed_join_carries_its_centre(case) -> None:
    """56c43d55, 967624e1, 1078c14b: the node file holds the rows and the joins it was given, in their order; a row
    without a controller has no tl attribute, and a join carries x and y exactly when a position is known for its
    nodes (left-hand builds: netconvert 1.27.1 places a join without one at y = -2^30)."""
    rows, joins, positions = case
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "groups.nod.xml"
        osm_network._write_signal_node_file(path, rows, joins, positions)
        root = ET.parse(path).getroot()
    assert [(node.get("id"), node.get("type"), node.get("tl")) for node in root.iter("node")] == rows
    read = [(join.get("nodes").split(), (join.get("x"), join.get("y"))) for join in root.iter("join")]
    assert [nodes for nodes, _ in read] == joins
    for nodes, (x, y) in read:
        position = positions.get(tuple(sorted(nodes)))
        if position is None:
            assert x is None and y is None
        else:
            assert (float(x), float(y)) == pytest.approx(position, abs=0.0006)


@given(st.lists(st.tuples(st.sampled_from(["SL_1", "SL_22", "joinedS_1_2", "7"]),
                          st.lists(st.integers(0, 240).map(lambda halves: halves / 2), min_size=1, max_size=6)),
                max_size=5, unique_by=lambda row: row[0]),
       st.sampled_from(["SL_", "joinedS_", ""]))
@settings(max_examples=60)
def test_a_program_cycle_is_the_sum_of_its_phases(programs, prefix) -> None:
    """32e49ede, 6b76cd3d: the cycle the 90 s limit is held against is the sum of the phase durations of a
    program, read for exactly the controllers whose id starts with the asked prefix."""
    text = "<net>" + "".join(
        f'<tlLogic id="{name}" type="static">' + "".join(f'<phase duration="{duration}" state="G"/>' for duration in durations)
        + "</tlLogic>" for name, durations in programs) + "</net>"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "master.net.xml"
        path.write_text(text, encoding="utf-8")
        cycles = osm_network._program_cycles(path, prefix)
    assert cycles == {name: sum(durations) for name, durations in programs if name.startswith(prefix)}


_BUILD_OSM = """<osm version="0.6">
  <node id="1" lat="51.0" lon="13.700"/>
  <node id="2" lat="51.0" lon="13.701"><tag k="highway" v="traffic_signals"/></node>
  <node id="3" lat="51.0" lon="13.7013"><tag k="highway" v="traffic_signals"/></node>
  <node id="4" lat="51.0" lon="13.703"><tag k="highway" v="traffic_signals"/></node>
  <node id="5" lat="51.001" lon="13.703"/>
  <way id="10"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><tag k="highway" v="primary"/></way>
  <way id="20"><nd ref="4"/><nd ref="5"/><tag k="highway" v="cycleway"/></way>
</osm>"""
_BUILD_BBOX = "13.6000,50.9800,13.9000,51.1500"


def _plain_nodes(controllers: dict[str, str]) -> str:
    rows = "".join(f'<node id="{node}" x="{70 * int(node)}" y="0" type="traffic_light" tl="{tl}"/>'
                   for node, tl in controllers.items())
    return f'<nodes><node id="1" x="0" y="0" type="priority"/>{rows}</nodes>'


def _fake_netconvert(calls: list[list[str]], plain_nodes: str, *, import_crashes: int = 0, import_fails: bool = False):
    """netconvert as the build sees it: plain files for a plain prefix and ``<net/>`` for an output file. The
    import of the master crashes ``import_crashes`` times first, or fails for good."""
    crashes_left = [import_crashes]

    def run(command, *, cwd, timeout_seconds):
        calls.append([str(part) for part in command])
        if "--osm.all-attributes" in command and (import_fails or crashes_left[0]):
            crashes_left[0] -= 1
            return CommandResult(command=command, cwd=str(cwd), status="fail", returncode=1 if import_fails else -11)
        if "--plain-output-prefix" in command:
            prefix = Path(cwd) / command[command.index("--plain-output-prefix") + 1]
            Path(f"{prefix}.nod.xml").write_text(plain_nodes, encoding="utf-8")
            if "--output-file" in command:
                for suffix, text in ((".edg.xml", "<edges/>"), (".con.xml", "<connections/>"), (".tll.xml", "<tlLogics/>")):
                    Path(f"{prefix}{suffix}").write_text(text, encoding="utf-8")
        if "--output-file" in command:
            output = Path(command[command.index("--output-file") + 1])
            (output if output.is_absolute() else Path(cwd) / output).write_text("<net/>", encoding="utf-8")
        return CommandResult(command=command, cwd=str(cwd), status="pass", returncode=0)

    return run


def _sumo_home(root: Path) -> Path:
    typemaps = root / "sumo home" / "data" / "typemap"
    typemaps.mkdir(parents=True)
    for name in osm_network.REFERENCE_VISUAL_SUMO_TYPEMAPS:
        (typemaps / name).write_text(f"<types><!-- {name} --></types>", encoding="utf-8")
    return root / "sumo home"


@st.composite
def _build_requests(draw):
    profile = draw(st.sampled_from(["vehicle_core", "multimodal", "multimodal", "reference_visual_detail"]))
    modes = (draw(st.sampled_from([None, ["bicycle"], ["pedestrian"], ["pedestrian", "bicycle"]]))
             if profile == "multimodal" else None)
    return {"netconvert_profile": profile, "multimodal_modes": modes,
            "traffic_side": draw(st.sampled_from(["right", "left", "LEFT", "left_hand", "rht"])),
            "output_precision": draw(st.one_of(st.none(), st.integers(0, 9)))}


@pytest.mark.xfail(strict=True, reason=(
    'multimodal build whose master netconvert run crashes three times: KeyError '
    "'not_applied_count'"
))
@given(_build_requests(), st.booleans(), st.integers(0, 3))
@settings(max_examples=40)
def test_every_netconvert_run_of_a_build_carries_the_side_the_program_type_and_one_precision(
    request, joined, crashes,
) -> None:
    """9d87bce3 and log 2026-12-10 (the last compile step lost the actuated programs), 1078c14b, ab065788,
    e55af0d4, 56c43d55, 59915ec9, fac66786: in every profile, each run that writes a net (the import and the
    compile from the plain files) names the actuated program type once, one --precision (the requested one) and,
    outside the visual profiles, turnarounds at dead ends only; every run of the build has --lefthand exactly in a
    left-hand build; the multimodal import never joins signals itself; the type maps are recorded with the hash of
    their bytes; a crashed import is repeated and recorded; and the source OSM file is not changed."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        source = root / "input.osm.xml"
        source.write_text(_BUILD_OSM, encoding="utf-8")
        calls: list[list[str]] = []
        plain_nodes = _plain_nodes({"2": "joinedS_2_3", "3": "joinedS_2_3", "4": "4"} if joined else {"2": "2", "4": "4"})
        report = osm_network.build_osm_network(
            bbox=_BUILD_BBOX, prefix="demo", output_dir=root / "build", source_osm_path=source,
            allowed_highways={"primary", "cycleway"}, sumo_home=_sumo_home(root),
            command_runner=_fake_netconvert(calls, plain_nodes, import_crashes=crashes), **request)
        assert source.read_text(encoding="utf-8") == _BUILD_OSM
        survived = crashes <= 2  # a crashed run is repeated up to twice
        assert report["status"] == ("pass" if survived else "fail")
        left = request["traffic_side"].lower().startswith("left")
        visual = request["netconvert_profile"] == "reference_visual_detail"
        multimodal = request["netconvert_profile"] == "multimodal"
        writers = [command for command in calls if "--output-file" in command]
        imports = [command for command in writers if "--osm.all-attributes" in command]
        assert len(imports) == min(crashes, 2) + 1
        assert len(writers) == len(imports) + int(multimodal and joined and survived)
        for command in calls:
            assert command.count("--lefthand") == int(left)
        for command in writers:
            assert command.count("--tls.default-type") == 1
            assert command[command.index("--tls.default-type") + 1] == "actuated"
            assert command.count("--precision") == 1
            assert command.count("--no-turnarounds.except-deadend") == int(not visual) and "--no-turnarounds" not in command
            if request["output_precision"] is not None:
                assert command[command.index("--precision") + 1] == str(request["output_precision"])
        assert len({command[command.index("--precision") + 1] for command in writers}) == 1
        for command in imports:
            assert ("--tls.join" in command) == (not multimodal)
            assert ("--type-files" in command) == visual
        if not survived:
            return
        assert str(report["netconvert_precision"]) == imports[0][imports[0].index("--precision") + 1]
        assert report["traffic_side"] == ("left" if left else "right")
        manifest = json.loads(Path(report["build_manifest_file"]).read_text(encoding="utf-8"))
        assert [row["retry"] for row in manifest["netconvert"]["crash_retries"]] == list(range(1, crashes + 1))
        assert {row["returncode"] for row in manifest["netconvert"]["crash_retries"]} <= {-11}
        recorded = report["netconvert_type_map_inputs"]
        assert len(recorded) == (4 if visual else 0)
        for row in recorded:
            assert row["sha256"] == hashlib.sha256(Path(row["path"]).read_bytes()).hexdigest()


@pytest.mark.xfail(strict=True, reason=(
    "multimodal build whose import fails: KeyError 'not_applied_count' instead of a fail "
    'report'
))
@given(_build_requests(), st.booleans())
@settings(max_examples=25)
def test_a_build_whose_import_fails_reports_fail_and_does_not_raise(request, joined) -> None:
    """fac66786, 56c43d55 (found by this property: with joined signal groups a failed multimodal import raised
    KeyError 'not_applied_count'): when netconvert does not build the master, every profile returns status fail and
    says that the net file was not created."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        source = root / "input.osm.xml"
        source.write_text(_BUILD_OSM, encoding="utf-8")
        plain_nodes = _plain_nodes({"2": "joinedS_2_3", "3": "joinedS_2_3"} if joined else {"2": "2"})
        report = osm_network.build_osm_network(
            bbox=_BUILD_BBOX, prefix="demo", output_dir=root / "build", source_osm_path=source,
            allowed_highways={"primary", "cycleway"}, sumo_home=_sumo_home(root),
            command_runner=_fake_netconvert([], plain_nodes, import_fails=True), **request)
    assert (report["status"], report["claim_status"]) == ("fail", "construction-invalid")
    assert any("net file was not created" in warning for warning in report["warnings"])


@given(st.one_of(st.integers(-9, -1), st.booleans(), st.floats(0, 9), st.sampled_from(["6", "", [6], (2,)])))
@settings(max_examples=40)
def test_a_precision_that_is_no_whole_number_from_zero_stops_the_build_before_netconvert(precision) -> None:
    """e55af0d4: the coordinate precision of a build is a non-negative integer; anything else (a bool, a float, a
    text, a negative number) is refused with status fail before any file is written or netconvert runs."""
    calls: list[list[str]] = []
    with tempfile.TemporaryDirectory() as folder:
        report = osm_network.build_osm_network(
            bbox=_BUILD_BBOX, output_dir=Path(folder) / "build", source_osm_path=Path(folder) / "missing.osm.xml",
            output_precision=precision, command_runner=_fake_netconvert(calls, "<nodes/>"))
        assert not (Path(folder) / "build").exists()
    assert report["status"] == "fail" and "output_precision" in report["error"] and calls == []


@st.composite
def _access_reports(draw):
    status = draw(st.sampled_from(["pass", "pass", "review_required", "blocked"]))
    reasons = draw(st.lists(st.sampled_from(["destination_only", "private_through_road", "unknown_tag"]), max_size=5))
    reverted = draw(st.dictionaries(st.sampled_from(["bicycle", "bus", "pedestrian"]), st.integers(1, 40), max_size=3))
    return {"status": status, "changed_lane_count": draw(st.integers(0, 9)),
            "connectivity_review_required": draw(st.booleans()),
            "review": [{"findings": [{"reason": reason}]} for reason in reasons],
            "added_class_movements": {"reverted_by_class": reverted}}


@given(_access_reports())
@settings(max_examples=40)
def test_the_build_status_follows_the_access_correction_and_names_its_reason(access) -> None:
    """e3da57b5: a build that netconvert finished is pass, review_required or fail as the OSM access correction
    says; a review names one of two reasons (classes that could not be reverted, or findings left open, each open
    reason counted once in the warning), and every reverted class is named with its count."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        source = root / "input.osm.xml"
        source.write_text(_BUILD_OSM, encoding="utf-8")
        with mock.patch("astra_sumo.core.osm_access.correct_osm_access_permissions", return_value=dict(access)):
            report = osm_network.build_osm_network(
                bbox=_BUILD_BBOX, prefix="demo", output_dir=root / "build", source_osm_path=source,
                allowed_highways={"primary"}, command_runner=_fake_netconvert([], "<nodes/>"))
        manifest = json.loads(Path(report["build_manifest_file"]).read_text(encoding="utf-8"))
    expected = {"pass": "pass", "review_required": "review_required", "blocked": "fail"}[access["status"]]
    assert report["status"] == manifest["status"] == expected
    assert report["claim_status"] == ("construction-invalid" if expected == "fail" else "diagnostic-demo")
    text = " ".join(report["warnings"])
    for name, count in access["added_class_movements"]["reverted_by_class"].items():
        assert f"{name} {count}" in text
    if expected != "review_required":
        assert "reason" not in report and "reason" not in manifest
    elif access["connectivity_review_required"]:
        assert report["reason"] == manifest["reason"] == "newly_allowed_modes_require_connectivity_review"
    else:
        assert report["reason"] == manifest["reason"] == "osm_access_findings_open"
        reasons = [finding["reason"] for row in access["review"] for finding in row["findings"]]
        for reason in set(reasons):
            assert f"{reason} {reasons.count(reason)}" in text


def _settle(root: Path, found_in_round, *, changes=None, long_cycles=(), link_counts=None, with_finish=True,
            trapped=(), two_rounds=False):
    """_settle_master_signals on a master whose join rounds find ``found_in_round(round, joins)``.

    netconvert and the readers of its output are replaced: a join named in ``long_cycles`` has a program over the
    limit while it is built, ``link_counts`` are the links of joined junctions, ``changes`` the restriction changes
    of a group (by its node set), ``trapped`` the controllers the regrouping cannot free from a series trap.
    Returns the report, the build result and what the loop asked for (the joins of each regrouping, the finish).
    """
    from astra_sumo.core import split_junctions

    net_file, node_file = root / "master.net.xml", root / "groups.nod.xml"
    net_file.write_text("<net/>", encoding="utf-8")
    node_file.write_text("<nodes/>", encoding="utf-8")
    osm_network._write_turn_patch(root / "turns.con.xml", {})
    seen: dict = {"joins": [], "regroups": [], "finished": None, "searches": 0}
    view = split_junctions.NetView(link_counts=dict(link_counts or {}))

    def check(*_):
        built = {split_junctions.cluster_id(nodes) for nodes in seen["joins"]}
        return {"status": "pass", "not_applied_count": 0, "series_traps": [], "long_centre_cycles": {},
                "long_joined_cycles": {cluster: 120.0 for cluster in sorted(built & set(long_cycles))}}

    def groups(*_, **__):
        seen["searches"] += 1
        return {"edge_m": 7.5, "controller_edge_m": 7.5, "span_m": 75.0, "linker_edge_count": 0,
                "controller_linker_edge_count": 0, "skipped": [],
                "groups": [{"nodes": list(nodes)} for nodes in found_in_round(seen["searches"], seen["joins"])]}

    def restriction_changes(before, after, fresh, restrictions):
        if seen["finished"] is not None:
            return []
        return [dict(row) for nodes in fresh for row in (changes or {}).get(frozenset(nodes), [])]

    def regroup(**fallbacks):
        seen["joins"] = [list(nodes) for nodes in fallbacks["joins"]]
        seen["regroups"].append(seen["joins"])
        return {"status": "measured", "node_file": str(node_file), "node_file_sha256": "0" * 64,
                "stop_line_centres": {"unresolved_series_trap_controllers": sorted(trapped)}}

    def finish(turns):
        seen["finished"] = turns
        return {"status": "pass"}

    with mock.patch.object(osm_network, "_signal_node_file_master_check", check), \
            mock.patch.object(osm_network, "_narrow_passenger_lanes", lambda *_: {}), \
            mock.patch.object(osm_network, "_dead_lane_repairs", lambda *_: {"status": "no_effect", "connections": {}}), \
            mock.patch.object(split_junctions, "read_net", lambda *_: view), \
            mock.patch.object(split_junctions, "osm_turn_restrictions", lambda *_: []), \
            mock.patch.object(split_junctions, "split_junction_groups", groups), \
            mock.patch.object(split_junctions, "restriction_changes", restriction_changes):
        grouping, result = osm_network._settle_master_signals(
            {"status": "measured", "node_file": str(node_file), "node_file_sha256": "0" * 64}, {"status": "pass"},
            net_file=net_file, osm_file=root / "area.osm.xml", regroup=regroup, rebuild=lambda: {"status": "pass"},
            lane_width_patch=root / "widths.edg.xml", turn_patch=root / "turns.con.xml",
            finish=finish if with_finish else None,
            geometry_groups=(lambda: {"status": "measured", "groups": [["g1", "g2"]]}) if two_rounds else None)
    return grouping, result, seen


_GROUP_FATES = ("clean", "clean", "opens_a_forbidden_turn", "loses_a_mandatory_turn", "opens_and_loses",
                "long_program", "too_many_links")


@given(st.lists(st.tuples(st.integers(2, 6), st.sampled_from(_GROUP_FATES), st.booleans()), min_size=1, max_size=5),
       st.booleans())
@settings(max_examples=50)
def test_a_join_stays_unless_a_guard_names_a_harm_and_every_lost_restriction_is_reported(groups, with_finish) -> None:
    """9e31a4c8, 941c5174, 9c8b45ff, ebecea41, log 2026-12-10 (a join that loses a mandatory turn), log 2026-12-12
    (a join a guard cannot settle stays and is reported): of the joins of a round, exactly those with a program
    over the limit, with more links than SUMO loads, or with a forbidden turn that no finish takes out are dropped.
    A join that loses a mandatory turn or whose controller stays in a series trap is kept; every restriction change
    is in the report, and the finish gets exactly the forbidden turns of the joins that are kept."""
    from astra_sumo.core.split_junctions import JUNCTION_LINK_LIMIT, cluster_id

    found, changes, fate_of, long_cycles, link_counts, trapped = [], {}, {}, set(), {}, set()
    for number, (size, fate, in_series_trap) in enumerate(groups):
        nodes = [f"{number}{letter}" for letter in "abcdef"[:size]]
        cluster = cluster_id(nodes)
        found.append(nodes)
        fate_of[cluster] = fate
        rows = []
        if fate in ("opens_a_forbidden_turn", "opens_and_loses"):
            rows.append({"id": f"{number}7", "restriction": "no_left_turn", "status": "newly_allowed", "group": nodes,
                         "links": [[f"in{number}", f"out{number}"]]})
        if fate in ("loses_a_mandatory_turn", "opens_and_loses"):
            rows.append({"id": f"{number}8", "restriction": "only_straight_on", "status": "mandatory_turn_lost",
                         "group": nodes, "links": []})
        changes[frozenset(nodes)] = rows
        if fate == "long_program":
            long_cycles.add(cluster)
        if fate == "too_many_links":
            link_counts[cluster] = JUNCTION_LINK_LIMIT + 1
        if in_series_trap:
            trapped.add(cluster)
    with tempfile.TemporaryDirectory() as folder:
        grouping, result, seen = _settle(
            Path(folder), lambda round_number, joins: found if round_number == 1 else [], changes=changes,
            long_cycles=long_cycles, link_counts=link_counts, with_finish=with_finish, trapped=trapped)
    opens = {cluster for cluster, fate in fate_of.items() if fate in ("opens_a_forbidden_turn", "opens_and_loses")}
    dropped = {cluster for cluster, fate in fate_of.items() if fate in ("long_program", "too_many_links")}
    dropped |= set() if with_finish else opens
    joining = grouping["split_junction_joins"]
    kept = [nodes for nodes in found if cluster_id(nodes) not in dropped]
    assert sorted(seen["joins"]) == sorted(kept) and result["status"] == "pass"
    assert joining["dropped_joins"] == sorted(dropped)
    assert (joining["join_count"], joining["joined_node_count"]) == (len(kept), sum(len(nodes) for nodes in kept))
    assert joining["status"] == ("measured" if kept else "no_effect")
    reported = [(row["id"], row["status"]) for row in joining["restriction_changes"]]
    assert reported == [(row["id"], row["status"]) for nodes in found for row in changes[frozenset(nodes)]]
    turns = sorted((f"in{number}", f"out{number}") for number, nodes in enumerate(found)
                   if cluster_id(nodes) in opens - dropped)
    assert seen["finished"] == (turns if with_finish else None)
    assert sorted(joining["deleted_turns"]) == sorted(opens - dropped)
    assert grouping["plain_finish"]["status"] == ("pass" if with_finish else "not_applicable")


@st.composite
def _two_join_rounds(draw):
    first = [[f"{number}{letter}" for letter in "abcde"[:draw(st.integers(2, 5))]]
             for number in range(draw(st.integers(1, 6)))]
    long_first = [draw(st.integers(0, 5)) == 0 for _ in first]
    order = draw(st.permutations(range(len(first))))
    later, taken = [], 0
    for number in range(draw(st.integers(0, 4))):
        count = draw(st.integers(0, 2))
        earlier, taken = list(order[taken:taken + count]), taken + count
        new_nodes = [f"x{number}{letter}" for letter in "ab"[:draw(st.integers(0, 2))]]
        later.append((earlier, new_nodes, draw(st.integers(0, 2)) == 0))
    return first, long_first, later


@given(_two_join_rounds())
@settings(max_examples=50)
def test_a_later_join_round_merges_into_the_earlier_joins_and_a_dropped_merge_gives_them_back(case) -> None:
    """ce3d3609, 681fcb08, log 2026-12-12 (later-round join groups were never built): a group of the second round
    that holds earlier joins becomes one join with them; when a guard drops the merged join, the earlier joins it
    replaced are joins again. No node of a join that passed its own round is left unjoined or joined twice."""
    from astra_sumo.core.split_junctions import cluster_id

    first, long_first, later = case
    kept_first = [nodes for nodes, long in zip(first, long_first) if not long]
    long_cycles = {cluster_id(nodes) for nodes, long in zip(first, long_first) if long}
    expected = {frozenset(nodes) for nodes in kept_first}
    second, merged_count = [], 0
    for earlier, new_nodes, long in later:
        parts = [first[index] for index in earlier if not long_first[index]]
        if len(parts) + len(new_nodes) < 2:
            continue
        second.append([cluster_id(nodes) for nodes in parts] + new_nodes)
        whole = sorted({*new_nodes, *(node for nodes in parts for node in nodes)})
        merged_count += bool(parts)
        if long:
            long_cycles.add(cluster_id(whole))
        else:
            expected = (expected - {frozenset(nodes) for nodes in parts}) | {frozenset(whole)}
    with tempfile.TemporaryDirectory() as folder:
        grouping, result, seen = _settle(
            Path(folder), lambda round_number, joins: {1: first, 2: second}.get(round_number, []),
            long_cycles=long_cycles, two_rounds=True)
    joining = grouping["split_junction_joins"]
    final = [frozenset(nodes) for nodes in seen["joins"]]
    assert len(final) == len(set(final)) and set(final) == expected and result["status"] == "pass"
    joined_nodes = [node for nodes in seen["joins"] for node in nodes]
    assert len(joined_nodes) == len(set(joined_nodes))
    assert {node for nodes in kept_first for node in nodes} <= set(joined_nodes)
    assert not [node for node in joined_nodes if node.startswith("cluster_")]
    assert seen["searches"] == 2 and len(joining["rounds"]) == 2
    assert joining["rounds"][1]["merged_with_earlier_joins"] == merged_count
    assert joining["dropped_joins"] == sorted(long_cycles)
    assert joining["join_count"] == len(expected)


@st.composite
def _crossing_clusters(draw):
    nodes = [str(number) for number in range(1, 11)]
    order = draw(st.permutations(nodes))
    sizes = draw(st.lists(st.integers(2, 4), min_size=1, max_size=3))
    groups, start = [], 0
    for size in sizes:
        if start + size <= len(order):
            groups.append(list(order[start:start + size]))
        start += size
    crossings = set(draw(st.lists(st.sampled_from(nodes), max_size=4)))
    signals = set(draw(st.lists(st.sampled_from(nodes), max_size=4))) - crossings
    ways = [(draw(st.lists(st.sampled_from(nodes), unique=True, min_size=2, max_size=6)),
             draw(st.sampled_from(["primary", "residential", "footway", None]))) for _ in range(draw(st.integers(0, 5)))]
    return groups, crossings, signals, ways


@given(_crossing_clusters())
@settings(max_examples=60)
def test_clusters_lose_their_crossing_signals_and_split_where_a_way_passes_one(case) -> None:
    """6b76cd3d: with crossing signals taken out of netconvert's clusters, no cluster holds one; two members stay
    together exactly when a highway way runs between them without passing a crossing signal of their cluster; a
    cluster without a crossing signal is returned as it was, parts of one node are gone, and the OSM file is only
    read."""
    groups, crossings, signals, ways = case
    text = "<osm>" + "".join(
        f'<node id="{node}" lat="51.0" lon="13.7">'
        + ('<tag k="highway" v="crossing"/><tag k="crossing" v="traffic_signals"/>' if node in crossings else "")
        + ('<tag k="highway" v="traffic_signals"/>' if node in signals else "") + "</node>"
        for node in map(str, range(1, 11)))
    text += "".join(
        f'<way id="{90 + index}">' + "".join(f'<nd ref="{ref}"/>' for ref in refs)
        + (f'<tag k="highway" v="{highway}"/>' if highway else '<tag k="building" v="yes"/>') + "</way>"
        for index, (refs, highway) in enumerate(ways)) + "</osm>"
    with tempfile.TemporaryDirectory() as folder:
        osm_file = Path(folder) / "area.osm.xml"
        osm_file.write_text(text, encoding="utf-8")
        found, report = osm_network._without_crossing_signals([list(nodes) for nodes in groups], osm_file)
        assert osm_file.read_text(encoding="utf-8") == text
    expected = []
    for nodes in groups:
        if not set(nodes) & crossings:
            expected.append(frozenset(nodes))
            continue
        linked = {node: {node} for node in nodes if node not in crossings}
        for refs, highway in ways:
            run: list[str] = []
            for ref in [*refs, None]:
                if ref is None or ref in crossings and ref in nodes:
                    for node in run:
                        merged = set().union(*(linked[other] for other in run))
                        linked[node] = merged
                        for other in merged:
                            linked[other] = merged
                    run = []
                elif ref in linked and highway:
                    run.append(ref)
        expected += {frozenset(part) for part in linked.values() if len(part) > 1}
    assert sorted(map(sorted, found)) == sorted(map(sorted, expected))
    assert not {node for nodes in found for node in nodes} & crossings
    assert len([node for nodes in found for node in nodes]) == len({node for nodes in found for node in nodes})
    assert [nodes for nodes in groups if not set(nodes) & crossings] == [nodes for nodes in groups if nodes in found
                                                                         and not set(nodes) & crossings]
    in_clusters = crossings & {node for nodes in groups for node in nodes}
    assert report["status"] == ("measured" if in_clusters else "no_effect")
    assert report["crossing_signal_node_count"] == len(in_clusters)


@given(st.lists(st.tuples(st.integers(-200, 200), st.integers(-200, 200)), min_size=3, max_size=8),
       st.lists(st.lists(st.integers(0, 9), unique=True, min_size=2, max_size=4), min_size=1, max_size=4,
                unique_by=lambda group: tuple(sorted(group))),
       st.randoms(use_true_random=False))
@settings(max_examples=25)
def test_a_left_hand_join_is_placed_at_the_projected_mean_of_its_nodes(offsets, joins, random) -> None:
    """1078c14b: the position a left-hand build writes on a <join> row is the mean of the members' coordinates in
    the projection of the reference build, whatever the order of the members or of the joins; a join with a node
    the OSM file does not hold gets none, and without a projection no join does."""
    from pyproj import Transformer

    projection = "+proj=utm +zone=29 +ellps=WGS84 +datum=WGS84 +units=m +no_defs"
    lonlat = {str(index): (-6.27 + dx / 1e5, 53.35 + dy / 1e5) for index, (dx, dy) in enumerate(offsets)}
    named = [[str(index) for index in group] for group in joins]
    with tempfile.TemporaryDirectory() as folder:
        osm_file, plain = Path(folder) / "area.osm.xml", Path(folder) / "reference.nod.xml"
        osm_file.write_text("<osm>" + "".join(f'<node id="{node}" lat="{lat!r}" lon="{lon!r}"/>'
                                               for node, (lon, lat) in lonlat.items()) + "</osm>", encoding="utf-8")
        plain.write_text(f'<nodes><location netOffset="0,0" projParameter="{projection}"/></nodes>', encoding="utf-8")
        positions = osm_network._raw_join_positions(named, osm_file, plain)
        shuffled = [random.sample(group, len(group)) for group in random.sample(named, len(named))]
        assert osm_network._raw_join_positions(shuffled, osm_file, plain) == pytest.approx(positions)
        plain.write_text('<nodes><location netOffset="0,0" projParameter="!"/></nodes>', encoding="utf-8")
        assert osm_network._raw_join_positions(named, osm_file, plain) == {}
        assert osm_network._raw_join_positions(named, osm_file, Path(folder) / "missing.nod.xml") == {}
    transform = Transformer.from_crs("EPSG:4326", projection, always_xy=True)
    assert set(positions) == {tuple(sorted(group)) for group in named if set(group) <= set(lonlat)}
    for group, (x, y) in positions.items():
        points = [transform.transform(*lonlat[node]) for node in group]
        assert x == pytest.approx(sum(px for px, _ in points) / len(points), abs=1e-6)
        assert y == pytest.approx(sum(py for _, py in points) / len(points), abs=1e-6)
        assert min(px for px, _ in points) - 1e-6 <= x <= max(px for px, _ in points) + 1e-6
