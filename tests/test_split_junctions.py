from pathlib import Path

import pytest

from astra_sumo.core.split_junctions import (
    NetView,
    cluster_id,
    osm_turn_restrictions,
    read_net,
    restriction_changes,
    split_junction_groups,
)


def _edge(edge_id: str, start: str, end: str, length: float, allow: str = "") -> str:
    lane = f'<lane id="{edge_id}_0" index="0" length="{length}"{f" allow={chr(34)}{allow}{chr(34)}" if allow else ""}/>'
    return f'<edge id="{edge_id}" from="{start}" to="{end}">{lane}</edge>'


def _split_net(path: Path, *, inner_m: float = 0.2) -> Path:
    """Two halves A and B of one junction, 12 m apart, linked by an inner edge; arms 1-4 and a side node S at B."""
    junctions = {"A": (0, 0), "B": (12, 0), "1": (-100, 0), "2": (0, 100), "3": (112, 0), "4": (12, -100),
                 "S": (12, 100)}
    edges = [_edge("a1", "1", "A", 100), _edge("a1r", "A", "1", 100), _edge("a2", "2", "A", 100),
             _edge("a2r", "A", "2", 100), _edge("b3", "B", "3", 100), _edge("b3r", "3", "B", 100),
             _edge("b4", "4", "B", 100), _edge("b4r", "B", "4", 100), _edge("bs", "B", "S", 100),
             _edge("ab", "A", "B", inner_m), _edge("ba", "B", "A", inner_m)]
    text = "".join(edges) + "".join(f'<junction id="{node}" type="priority" x="{x}" y="{y}"/>'
                                    for node, (x, y) in junctions.items())
    text += ('<connection from="a1" to="ab" fromLane="0" toLane="0"/><connection from="ab" to="b3" fromLane="0" '
             'toLane="0"/><connection from="ab" to="b4r" fromLane="0" toLane="0"/>'
             # A turn only buses may take and one closed to cars are no passenger links.
             '<connection from="a2" to="ab" fromLane="0" toLane="0" allow="bus bicycle"/>'
             '<connection from="b4" to="ba" fromLane="0" toLane="0" disallow="passenger"/>'
             '<connection from="b4" to="b3" fromLane="0" toLane="0" disallow="bus"/>')
    path.write_text(f"<net>{text}</net>", encoding="utf-8")
    return path


@pytest.fixture
def narrow_limits(monkeypatch) -> None:
    """The limits these mechanism tests were written with: a 1 m link edge and 30 m and 40 m spans."""
    from astra_sumo.core import split_junctions

    monkeypatch.setattr(split_junctions, "SPLIT_EDGE_M", 1.0)
    monkeypatch.setattr(split_junctions, "SPLIT_SPAN_M", 30.0)
    monkeypatch.setattr(split_junctions, "JOIN_SPAN_M", 40.0)
    monkeypatch.setattr(split_junctions, "WIDE_GROUP_LINK_STEPS_M", ())


@pytest.mark.usefixtures("narrow_limits")
def test_split_junction_groups_join_halves_linked_by_a_swallowed_edge(tmp_path: Path) -> None:
    view = read_net(_split_net(tmp_path / "net.xml"))
    found = split_junction_groups(view)

    assert (found["linker_edge_count"], [row["nodes"] for row in found["groups"]]) == (2, [["A", "B"]])
    assert found["groups"][0]["span_m"] == 12.0
    assert view.passenger_links == {"a1": {"ab"}, "ab": {"b3", "b4r"}, "b4": {"b3"}}
    # A longer inner edge links nothing.
    assert split_junction_groups(read_net(_split_net(tmp_path / "long.xml", inner_m=5.0)))["groups"] == []
    assert split_junction_groups(view, excluded={"B"})["skipped"][0]["reason"] == "excluded_after_check"


@pytest.mark.usefixtures("narrow_limits")
def test_split_junction_groups_take_in_whole_controllers_and_skip_wide_ones() -> None:
    view = NetView(
        edges={"ab": ("A", "B", [0.2], True, True), **{f"{node}{arm}": (node, f"{node}{arm}x", [50.0], True, True)
                                                       for node in "ABC" for arm in "123"}},
        junctions={"A": ("traffic_light", 0, 0), "B": ("priority", 10, 0), "C": ("traffic_light", 40, 0)},
        controller_nodes={"SL_A": {"A", "C"}})
    found = split_junction_groups(view)

    # A's controller also signals C, so the group grows to A, B, C and is then 40 m across.
    assert found["groups"] == [] and found["skipped"][0]["nodes"] == ["A", "B", "C"]
    assert found["skipped"][0]["reason"] == "controller_closure_too_wide"
    assert [row["nodes"] for row in split_junction_groups(view, span_m=50.0)["groups"]] == [["A", "B", "C"]]


@pytest.mark.usefixtures("narrow_limits")
def test_split_junction_groups_join_a_short_median_edge_inside_one_controller() -> None:
    def view(controllers: dict[str, set[str]], inner_m: float) -> NetView:
        return NetView(
            edges={"ab": ("A", "B", [inner_m], True, True),
                   **{f"{node}{arm}": (node, f"{node}{arm}x", [50.0], True, True) for node in "AB" for arm in "123"}},
            junctions={"A": ("traffic_light", 0, 0), "B": ("traffic_light", 10, 0)}, controller_nodes=controllers)

    # A 2.6 m median edge stores no car: one controller on both halves makes them one junction.
    found = split_junction_groups(view({"SL_A": {"A", "B"}}, 2.6))
    assert [row["nodes"] for row in found["groups"]] == [["A", "B"]]
    assert (found["linker_edge_count"], found["controller_linker_edge_count"]) == (1, 1)
    # Two controllers, no controller, or an edge that holds a car: left alone.
    assert split_junction_groups(view({"x": {"A"}, "y": {"B"}}, 2.6))["groups"] == []
    assert split_junction_groups(view({}, 2.6))["groups"] == []
    assert split_junction_groups(view({"SL_A": {"A", "B"}}, 8.0))["groups"] == []


@pytest.mark.usefixtures("narrow_limits")
def test_split_junction_groups_keep_a_wide_controller_centre_apart_and_fall_back_to_its_short_edges() -> None:
    # One controller on A, B, C, D in a row, 20 m apart. A-B is a 0.2 m edge, B-C and C-D are 3 m median edges.
    arms = {f"{node}{arm}": (node, f"{node}{arm}x", [50.0], True, True) for node in "ABCD" for arm in "123"}
    wide = NetView(
        edges={"ab": ("A", "B", [0.2], True, True), "bc": ("B", "C", [3.0], True, True), "cd": ("C", "D", [3.0], True, True),
               **arms},
        junctions={node: ("traffic_light", 20.0 * index, 0.0) for index, node in enumerate("ABCD")},
        controller_nodes={"SL_A": {"A", "B"}, "SL_B": {"B", "C"}, "SL_C": {"C", "D"}})
    found = split_junction_groups(wide)

    # All four as one junction would be 60 m across: only the part joined by the 0.2 m edge stays, and its two
    # controllers pull C and D back in, so that part is skipped as before.
    assert [row["reason"] for row in found["skipped"]] == ["controller_group_too_wide", "controller_closure_too_wide"]
    assert found["groups"] == []
    assert [row["nodes"] for row in split_junction_groups(wide, span_m=70.0)["groups"]] == [["A", "B", "C", "D"]]
    # Without the controller on B and C, the 0.2 m pair is joined on its own.
    narrow = NetView(edges=wide.edges, junctions=wide.junctions, controller_nodes={"SL_C": {"C", "D"}})
    assert [row["nodes"] for row in split_junction_groups(narrow)["groups"]] == [["A", "B"], ["C", "D"]]


@pytest.mark.usefixtures("narrow_limits")
def test_split_junction_groups_join_an_unsignalised_median_whose_two_edges_only_give_way(monkeypatch) -> None:
    from astra_sumo.core import split_junctions

    # Two carriageways cross at A and B, 13 m apart; the median edges ab and ba are 1.2 m long.
    arms = {f"{node}{arm}": (node, f"{node}{arm}x", [50.0], True, True) for node in "AB" for arm in "12"}

    def median(yielding: set[str], controllers: dict[str, set[str]] | None = None) -> NetView:
        return NetView(
            edges={"ab": ("A", "B", [1.2], True, True), "ba": ("B", "A", [1.2], True, True), **arms},
            junctions={"A": ("priority", 0.0, 0.0), "B": ("priority", 13.0, 0.0)},
            controller_nodes=controllers or {}, yielding_edges=yielding)

    found = split_junction_groups(median({"ab", "ba"}))
    assert ([row["nodes"] for row in found["groups"]], found["median_linker_edge_count"]) == ([["A", "B"]], 2)
    # A car on a median edge that has the right of way leaves it; two signals are the controller rule's case.
    assert split_junction_groups(median({"ab"}))["groups"] == []
    assert split_junction_groups(median({"ab", "ba"}, {"1": {"A"}, "2": {"B"}}))["groups"] == []
    monkeypatch.setattr(split_junctions, "SPLIT_JOIN_YIELDING_MEDIANS", False)
    assert split_junction_groups(median({"ab", "ba"}))["groups"] == []


def test_cluster_groups_read_the_members_from_joined_node_ids() -> None:
    from astra_sumo.core.split_junctions import cluster_groups

    # A plain node, a one-node id and an id netconvert cut name no group.
    assert cluster_groups(["7", "cluster_3_1_2", "cluster_4_5", "cluster_1_2_3_4_#2more", "cluster_9"]) == [
        ["1", "2", "3"], ["4", "5"]]


def test_split_junction_groups_take_the_groups_of_a_geometry_join() -> None:
    # A and B are two junctions with an 8 m edge between them: it holds a car, so the split rule leaves them apart.
    arms = {f"{node}{arm}": (node, f"{node}{arm}x", [50.0], True, True) for node in "AB" for arm in "12"}
    view = NetView(edges={"ab": ("A", "B", [8.0], True, True), **arms},
                   junctions={"A": ("priority", 0.0, 0.0), "B": ("priority", 8.0, 0.0)})

    assert split_junction_groups(view)["groups"] == []
    found = split_junction_groups(view, geometry_groups=[["B", "A"], ["A", "gone"]])
    assert [row["nodes"] for row in found["groups"]] == [["A", "B"]]
    # A group with a node the net does not have is counted and left out; no edge was found by length.
    assert (found["geometry_group_count"], found["geometry_groups_not_in_net"], found["linker_edge_count"]) == (1, 1, 0)
    skipped = split_junction_groups(view, geometry_groups=[["A", "B"]], excluded={"A"})
    assert (skipped["groups"], [row["reason"] for row in skipped["skipped"]]) == ([], ["excluded_after_check"])


def test_a_node_where_a_road_leaves_the_network_is_left_out_of_a_join() -> None:
    # Bellevue, Zurich: the last 8 m of the street beyond the box run from B to X. X links to B by length and by geometry.
    arms = {f"{node}{arm}": (node, f"{node}{arm}x", [50.0], True, True) for node in "AB" for arm in "12"}
    view = NetView(edges={"ab": ("A", "B", [0.2], True, True), "bx": ("B", "X", [0.5], True, True), **arms},
                   junctions={"A": ("priority", 0.0, 0.0), "B": ("priority", 8.0, 0.0), "X": ("priority", 16.0, 0.0)})
    groups = [["A", "B", "X"]]

    assert [row["nodes"] for row in split_junction_groups(view, geometry_groups=groups)["groups"]] == [["A", "B", "X"]]
    assert [row["nodes"] for row in split_junction_groups(view, geometry_groups=groups, exits=["X"])["groups"]] == [["A", "B"]]


def _merge_inside(*, back_m: float = 10.2, bridge_m: float = 4.5, quay_m: float = 9.7, neighbour_x: float = -80.0,
                  other_road: bool = False, turn_back: bool = False) -> NetView:
    """Kennedybruecke, Hamburg: from the signal S two streams run over short edges into the merge M, one of them past the
    shape node Q, and from M back to S. The next junction N hangs on S by an edge of 0.2 m."""
    edges = {"bridge": ("S", "M", [bridge_m], True, True), "quay1": ("S", "Q", [0.2], True, True), "quay2": ("Q", "M", [quay_m], True, True),
             "on": ("M", "S", [back_m], True, True), "out": ("S", "x", [90.0], True, True), "side": ("M", "y", [90.0], True, True),
             "west": ("N", "S", [0.2], True, True), "south": ("z", "S", [90.0], True, True), "n1": ("n1", "N", [90.0], True, True),
             "n2": ("n2", "N", [90.0], True, True), "back": ("S", "z", [90.0], True, True)}
    links = {"west": {"bridge"}, "south": {"quay1"}, "quay1": {"quay2"}, "quay2": {"on", "side"}, "bridge": {"on"}, "on": {"out"},
             "n1": {"west"}, "n2": {"west"}}
    if other_road:
        edges["other"] = ("o", "M", [3.0], True, True)
        links["other"] = {"on"}
    if turn_back:  # the way on from M leaves; only a turn back leads to S again
        edges["on"] = ("M", "w", [3.0], True, True)
        edges["home"] = ("M", "S", [4.0], True, True)
        links |= {"quay2": {"on"}, "bridge": {"on"}, "on": set()}
    view = NetView(edges=edges, passenger_links=links, junctions={
        "S": ("traffic_light", 0.0, 0.0), "M": ("priority", 6.0, 0.0), "Q": ("priority", 1.0, 1.0), "N": ("priority", neighbour_x, 0.0)})
    for edge_id, (start, end, *_) in edges.items():
        view.outgoing.setdefault(start, []).append(edge_id)
        view.incoming.setdefault(end, []).append(edge_id)
    return view


def test_a_merge_inside_a_signalised_intersection_is_joined_to_it_without_the_far_neighbour() -> None:
    def groups(**changes) -> list[list[str]]:
        return [row["nodes"] for row in split_junction_groups(_merge_inside(**changes))["groups"]]

    # With N the junction would be 86 m wide, and before this rule nothing at all was joined.
    assert groups() == [["M", "Q", "S"]]
    # A neighbour that fits is joined as well, as by the edges too short for a car.
    assert groups(neighbour_x=-10.0) == [["M", "N", "Q", "S"]]


@pytest.mark.parametrize("changes", [{"back_m": 16.5}, {"bridge_m": 10.5}, {"quay_m": 9.9}, {"other_road": True}, {"turn_back": True}])
def test_a_merge_is_inside_only_when_all_its_roads_come_from_the_signal_and_the_way_on_returns(changes: dict) -> None:
    from astra_sumo.core.split_junctions import junctions_inside_a_signal

    assert junctions_inside_a_signal(_merge_inside()) == [{"M", "Q", "S"}]
    assert junctions_inside_a_signal(_merge_inside(**changes)) == []
    # Neither is it where the merge or the signal must stay as it is.
    assert junctions_inside_a_signal(_merge_inside(), apart={"M"}) == []


def _signal_with_surroundings(*, stop_line_m: float = 12.0, side_street: bool = False, big_neighbour: bool = False) -> NetView:
    """A junction C with four arms. On the west arm a stop-line signal W stands ``stop_line_m`` before it, on the east arm a node E
    and 6 m behind it a foot crossing F; the road runs on in both directions."""
    edges = {"w1": ("w", "W", 80.0), "w2": ("W", "C", stop_line_m), "w3": ("C", "W", stop_line_m), "w4": ("W", "w", 80.0),
             "e1": ("C", "E", 5.0), "e2": ("E", "F", 6.0), "e3": ("F", "e", 80.0), "n1": ("n", "C", 80.0), "s1": ("C", "s", 80.0)}
    links = {"w1": {"w2"}, "w2": {"e1", "s1"}, "n1": {"w3", "s1", "e1"}, "w3": {"w4"}, "e1": {"e2"}, "e2": {"e3"}}
    kinds = {"C": "traffic_light", "W": "traffic_light", "E": "priority", "F": "traffic_light"}
    if side_street:  # a road that meets the main road at W: its cars drive west without touching C
        edges["x1"] = ("x", "W", 60.0)
        links["x1"] = {"w4", "w2"}
    if big_neighbour:  # a junction N of its own 10 m south of C
        edges |= {"s1": ("C", "N", 10.0), "n2": ("N", "p", 80.0), "n3": ("N", "q", 80.0), "n4": ("r", "N", 80.0), "n5": ("N", "t", 80.0)}
        links |= {"s1": {"n2", "n3", "n5"}, "n4": {"n2", "n3"}}
        kinds["N"] = "traffic_light"
    x = {"w": -90.0, "W": -stop_line_m, "C": 0.0, "E": 5.0, "F": 11.0, "e": 90.0}
    view = NetView(edges={key: (start, end, [length], True, True) for key, (start, end, length) in edges.items()}, passenger_links=links)
    for key, (start, end, _) in edges.items():
        view.outgoing.setdefault(start, []).append(key)
        view.incoming.setdefault(end, []).append(key)
        for node in (start, end):
            view.junctions[node] = (kinds.get(node, "priority"), x.get(node, 0.0), 0.0)
    return view


def test_the_signals_around_a_junction_belong_to_it() -> None:
    from astra_sumo.core.split_junctions import junctions_around_signals

    # The stop line, the foot crossing and the node between; the ends of the roads stay outside.
    assert junctions_around_signals(_signal_with_surroundings()) == [["C", "E", "F", "W"]]
    # Too far, or a street whose cars pass the stop line without going to the junction.
    assert junctions_around_signals(_signal_with_surroundings(stop_line_m=15.5)) == [["C", "E", "F"]]
    assert junctions_around_signals(_signal_with_surroundings(side_street=True)) == [["C", "E", "F"]]
    # The next junction has traffic of its own and stays a junction.
    assert junctions_around_signals(_signal_with_surroundings(big_neighbour=True)) == [["C", "E", "F", "W"]]
    # F shares its controller with a crossing somewhere else, W with the junction itself.
    view = _signal_with_surroundings()
    view.controller_nodes = {"far": {"F", "elsewhere"}, "own": {"C", "W"}}
    assert junctions_around_signals(view) == [["C", "W"]]
    # A signal 4 m away is one with the junction, though cars pass it to the side street.
    assert junctions_around_signals(_signal_with_surroundings(stop_line_m=4.0, side_street=True)) == [["C", "E", "F", "W"]]
    # Nothing without a signal is taken in for its own sake.
    view = _signal_with_surroundings(stop_line_m=20.0)
    view.junctions["F"] = ("priority", 11.0, 0.0)
    assert junctions_around_signals(view) == []


def test_signals_around_a_junction_without_one_make_it_one_junction() -> None:
    from astra_sumo.core.split_junctions import junctions_around_signals

    # Theodor-Heuss-Platz, Hamburg: the crossing area has no signal of its own, and a stop line stands on every road into it.
    edges = {"w1": ("w", "W", 80.0), "w2": ("W", "U", 9.0), "s1": ("s", "S", 80.0), "s2": ("S", "Q", 4.0), "s3": ("Q", "U", 5.0),
             "e1": ("U", "e", 80.0), "n1": ("U", "n", 80.0)}
    links = {"w1": {"w2"}, "w2": {"e1", "n1"}, "s1": {"s2"}, "s2": {"s3"}, "s3": {"n1", "e1"}}

    def view(**more: tuple[tuple[str, str, float], set[str]]) -> NetView:
        roads = edges | {key: road for key, (road, _) in more.items()}
        net = NetView(edges={key: (start, end, [length], True, True) for key, (start, end, length) in roads.items()},
                      passenger_links=links | {key: onward for key, (_, onward) in more.items()})
        for key, (start, end, _) in roads.items():
            net.outgoing.setdefault(start, []).append(key)
            net.incoming.setdefault(end, []).append(key)
            for node in (start, end):
                net.junctions[node] = ("traffic_light" if node in "WS" else "priority", 0.0, 0.0)
        return net

    assert junctions_around_signals(view()) == [["Q", "S", "U", "W"]]
    # A bus lane from S to U that crosses a cycle path at B: no car turns there, and every road of B stays inside.
    bus = {"b1": (("S", "B", 6.0), set()), "b2": (("B", "U", 6.0), set())}
    assert junctions_around_signals(view(**bus)) == [["B", "Q", "S", "U", "W"]]
    assert junctions_around_signals(view(**bus, b3=(("B", "far", 30.0), set()))) == [["Q", "S", "U", "W"]]
    # One road that comes in past no signal: the drivers at U give way, and the signals stay what they are.
    assert junctions_around_signals(view(x1=(("x", "U", 50.0), {"e1"}))) == []


def test_a_signal_that_cars_only_reach_from_a_junction_and_leave_to_it_belongs_to_it() -> None:
    from astra_sumo.core.split_junctions import junctions_around_signals

    # Zurich: cars that turned back at P stood 0.2 m from the junction C and locked it.
    def view(kind: str, length: float) -> NetView:
        roads = {"w": ("w", "C", 80.0), "e": ("C", "e", 80.0), "s": ("s", "C", 80.0), "p1": ("C", "P", length), "p2": ("P", "C", length)}
        net = NetView(edges={key: (start, end, [size], True, True) for key, (start, end, size) in roads.items()},
                      passenger_links={"w": {"e", "p1"}, "s": {"e"}, "p1": {"p2"}, "p2": {"e"}})
        net.junctions = {node: ("priority", 0.0, 0.0) for node in "wse"} | {"C": ("traffic_light", 0.0, 0.0), "P": (kind, 1.0, 0.0)}
        return net

    assert junctions_around_signals(view("traffic_light", 12.0)) == [["C", "P"]]
    assert junctions_around_signals(view("priority", 0.2)) == [["C", "P"]]
    # A short dead-end street stays a street.
    assert junctions_around_signals(view("priority", 12.0)) == []


def test_a_junction_takes_in_a_road_that_leaves_it_and_comes_straight_back() -> None:
    from astra_sumo.core.split_junctions import junctions_around_signals

    # Schaeferkampsallee, Hamburg: the main road left the joined junction C and entered it again 22 m on, for a second green.
    def view(middle: float) -> NetView:
        roads = {"w": ("w", "C", 80.0), "o1": ("C", "A", 4.5), "o2": ("A", "B", middle), "o3": ("B", "C", 0.2), "e": ("C", "e", 80.0),
                 "n1": ("n", "N", 80.0), "n2": ("N", "C", 9.0), "n3": ("C", "N", 9.0), "n4": ("N", "n", 80.0)}
        net = NetView(edges={key: (start, end, [size], True, True) for key, (start, end, size) in roads.items()},
                      passenger_links={"w": {"o1", "n3"}, "o1": {"o2"}, "o2": {"o3"}, "o3": {"e"}, "n1": {"n2"}, "n2": {"e", "o1"}, "n3": {"n4", "n2"}})
        net.junctions = {node: ("traffic_light" if node == "C" else "priority", 0.0, 0.0) for node in "wenNABC"}
        return net

    # N lies on a street of its own: only a turn back leads from there into C again.
    assert junctions_around_signals(view(17.6)) == [["A", "B", "C"]]
    assert junctions_around_signals(view(40.0)) == []


def test_a_junction_takes_its_nearest_signals_and_stays_within_the_width() -> None:
    from astra_sumo.core.split_junctions import junctions_around_signals

    view = _signal_with_surroundings()
    # C was joined from nodes that reach from -70 to 12 m: with W it would be 86 m wide at 74 m, with F it stays within 85 m.
    places = {"C": [(-70.0, 0.0), (12.0, 0.0)], "W": [(-74.0, 0.0)], "F": [(14.0, 0.0)]}
    assert junctions_around_signals(view, places) == [["C", "E", "F"]]
    assert junctions_around_signals(view, places, span_m=90.0) == [["C", "E", "F", "W"]]
    # A junction that is 87 m wide already takes both: neither makes it wider.
    assert junctions_around_signals(view, places | {"C": [(-74.0, 0.0), (13.0, 0.0)], "F": [(12.0, 0.0)], "E": [(9.0, 0.0)]}) == [["C", "E", "F", "W"]]
    assert junctions_around_signals(view, apart={"E"}) == [["C", "W"]]


def test_geometry_groups_keep_the_stop_line_signals_of_a_cluster() -> None:
    # S is a signal on the approach to junction A, with the road before and after it as its only neighbours. The
    # split rule leaves such a node apart; a cluster that names it keeps it, or the joined junction has no signal.
    arms = {f"{node}{arm}": (node, f"{node}{arm}x", [50.0], True, True) for node in "AB" for arm in "12"}
    view = NetView(edges={"xs": ("X", "S", [50.0], True, True), "sa": ("S", "A", [6.0], True, True),
                          "ab": ("A", "B", [8.0], True, True), **arms},
                   junctions={"A": ("priority", 0.0, 0.0), "B": ("priority", 8.0, 0.0), "S": ("traffic_light", -6.0, 0.0)})

    found = split_junction_groups(view, geometry_groups=[["A", "B", "S"]])
    assert [row["nodes"] for row in found["groups"]] == [["A", "B", "S"]]


@pytest.mark.usefixtures("narrow_limits")
def test_split_junction_groups_keep_every_join_within_the_span_and_fall_back_to_stronger_links() -> None:
    # Two geometry clusters (A-B and C-D, each 8 m) chained by a 0.2 m edge B-C: one group 48 m across. Without the
    # span limit it was joined whole; now it falls back to each cluster on its own.
    arms = {f"{node}{arm}": (node, f"{node}{arm}x", [50.0], True, True) for node in "ABCD" for arm in "12"}
    view = NetView(edges={"ab": ("A", "B", [8.0], True, True), "bc": ("B", "C", [0.2], True, True),
                          "cd": ("C", "D", [8.0], True, True), **arms},
                   junctions={"A": ("priority", 0.0, 0.0), "B": ("priority", 8.0, 0.0),
                              "C": ("priority", 40.0, 0.0), "D": ("priority", 48.0, 0.0)})

    found = split_junction_groups(view, geometry_groups=[["A", "B"], ["C", "D"]])
    assert [row["nodes"] for row in found["groups"]] == [["A", "B"], ["C", "D"]]
    assert [(row["nodes"], row["reason"]) for row in found["skipped"]] == [
        (["A", "B", "C", "D"], "geometry_chain_too_wide")]
    # A cluster that is too wide by itself falls back to its short edges; nodes outside every cluster keep theirs.
    wide = NetView(edges={**view.edges, "de": ("D", "E", [0.2], True, True),
                          **{f"E{arm}": ("E", f"E{arm}x", [50.0], True, True) for arm in "12"}},
                   junctions={**view.junctions, "C": ("priority", 40.0, 0.0), "D": ("priority", 85.0, 0.0),
                              "E": ("priority", 85.1, 0.0)})
    found = split_junction_groups(wide, geometry_groups=[["A", "B"], ["C", "D"]])
    assert [row["nodes"] for row in found["groups"]] == [["A", "B"], ["D", "E"]]
    # Clusters that fit are kept when the chain alone is too wide.
    close = NetView(edges=view.edges, junctions={**view.junctions, "C": ("priority", 8.1, 0.0),
                                                 "D": ("priority", 16.0, 0.0)})
    assert [row["nodes"] for row in split_junction_groups(close, geometry_groups=[["A", "B"], ["C", "D"]])["groups"]] \
        == [["A", "B", "C", "D"]]


@pytest.mark.usefixtures("narrow_limits")
def test_a_controller_closure_that_merges_two_linked_parts_is_held_to_the_controller_span() -> None:
    # A-B and C-D are each linked by a 0.2 m edge; one controller signals A and C, 35 m apart. The closure merges the
    # two parts without adding a node, so the group is a controller group and SPLIT_SPAN_M (30 m) applies, not 40 m.
    arms = {f"{node}{arm}": (node, f"{node}{arm}x", [50.0], True, True) for node in "ABCD" for arm in "12"}
    view = NetView(edges={"ab": ("A", "B", [0.2], True, True), "cd": ("C", "D", [0.2], True, True), **arms},
                   junctions={"A": ("traffic_light", 0.0, 0.0), "B": ("priority", 1.0, 0.0),
                              "C": ("traffic_light", 35.0, 0.0), "D": ("priority", 36.0, 0.0)},
                   controller_nodes={"SL_A": {"A", "C"}})
    found = split_junction_groups(view)
    assert found["groups"] == []
    assert [(row["nodes"], row["reason"]) for row in found["skipped"]] == [
        (["A", "B", "C", "D"], "controller_closure_too_wide")]


def test_access_junction_pairs_link_a_road_junction_to_the_service_junction_beside_it(tmp_path) -> None:
    from astra_sumo.core.split_junctions import access_junction_pairs

    nodes = {"R": (0, 0), "S": (6, 0), "S2": (6, 8), "P": (0, -7), "T": (30, 0),
             **{f"{node}{arm}": (100 + index, 100) for index, (node, arm) in enumerate(
                 (node, arm) for node in ("R", "S", "S2", "P", "T") for arm in "12")}}
    (tmp_path / "plain.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{node}" x="{x}" y="{y}"/>' for node, (x, y) in nodes.items()) + "</nodes>", encoding="utf-8")

    def edge(name: str, start: str, end: str, road: str, shape: str = "") -> str:
        return f'<edge id="{name}" from="{start}" to="{end}" type="highway.{road}"{shape}/>'

    arms = {"R": "residential", "S": "service", "S2": "service", "P": "footway", "T": "service"}
    (tmp_path / "plain.edg.xml").write_text("<edges>" + "".join(
        edge(f"{node}{arm}", node, f"{node}{arm}", road) for node, road in arms.items() for arm in "12") + "".join([
            edge("rs", "R", "S", "service"), edge("-rs", "S", "R", "service"),   # 6 m: the entrance
            edge("ss", "S", "S2", "service"),                                    # two service junctions
            edge("rp", "R", "P", "footway"),                                     # a path junction
            edge("rt", "R", "T", "service"),                                     # 30 m away
        ]) + "</edges>", encoding="utf-8")

    def pairs(distance_m: float) -> list[list[str]]:
        return access_junction_pairs(tmp_path / "plain.nod.xml", tmp_path / "plain.edg.xml", distance_m=distance_m)

    assert pairs(10.0) == [["R", "S"]]
    assert pairs(5.0) == [] and pairs(40.0) == [["R", "S"], ["R", "T"]]
    # The length is taken along the shape; a public road between the two nodes is no entrance.
    (tmp_path / "plain.edg.xml").write_text("<edges>" + "".join(
        edge(f"{node}{arm}", node, f"{node}{arm}", road) for node, road in arms.items() for arm in "12") + "".join([
            edge("rs", "R", "S", "service", ' shape="0,0 0,9 6,9 6,0"'), edge("rt", "R", "T", "service"),
            edge("road", "T", "R", "residential")]) + "</edges>", encoding="utf-8")
    assert pairs(40.0) == [["R", "S"]] and pairs(20.0) == []


def test_split_junction_groups_link_junctions_over_a_road_edge_cars_may_not_use(monkeypatch) -> None:
    from astra_sumo.core import split_junctions

    # A is on a street, B is where a service road closed to cars splits 0.3 m behind it: no vehicle edge, and to
    # the vehicle rules B has no neighbour at all.
    def view(length_m: float, road_edges: set[str], arms_at_b: str = "12") -> NetView:
        return NetView(
            edges={"ab": ("A", "B", [length_m], False, False),
                   **{f"A{arm}": ("A", f"A{arm}x", [50.0], True, True) for arm in "12"},
                   **{f"B{arm}": ("B", f"B{arm}x", [50.0], False, False) for arm in arms_at_b}},
            junctions={"A": ("priority", 0.0, 0.0), "B": ("priority", 4.0, 0.0)}, road_edges=road_edges)

    # Off by default: it cost joins outside TUM Ingolstadt (human-reference exam).
    assert split_junctions.ROAD_SPLIT_EDGE_M is None
    assert split_junction_groups(view(0.3, {"ab"}))["groups"] == []
    monkeypatch.setattr(split_junctions, "ROAD_SPLIT_EDGE_M", 0.5)
    found = split_junction_groups(view(0.3, {"ab"}))
    assert ([row["nodes"] for row in found["groups"]], found["road_linker_edge_count"], found["linker_edge_count"]) == (
        [["A", "B"]], 1, 0)
    # Not a path, not an edge that keeps half a metre, not a node the road only passes through.
    assert split_junction_groups(view(0.3, set()))["groups"] == []
    assert split_junction_groups(view(0.5, {"ab"}))["groups"] == []
    assert split_junction_groups(view(0.3, {"ab"}, arms_at_b="1"))["groups"] == []


def test_read_net_marks_the_edges_of_public_and_service_roads(tmp_path) -> None:
    net = tmp_path / "net.net.xml"
    net.write_text('<net>' + "".join(
        f'<edge id="{name}" from="a" to="b" type="{kind}"><lane id="{name}_0" length="5" allow="pedestrian"/></edge>'
        for name, kind in (("s", "highway.service"), ("r", "highway.residential|railway.tram"), ("f", "highway.footway"),
                           ("n", ""))) + "</net>", encoding="utf-8")
    assert read_net(net).road_edges == {"s", "r"}


def test_cluster_id_follows_netconvert() -> None:
    assert cluster_id(["2", "10", "1"]) == "cluster_1_10_2"
    assert cluster_id([str(n) for n in range(6)]) == "cluster_0_1_2_3_#2more"


def _restriction_view(links: dict[str, set[str]]) -> NetView:
    """Way 10 enters half A, ways 30 and 40 leave half B; 25 is the inner edge."""
    edges = {"10#0": ("1", "A", [50.0], True, True), "25": ("A", "B", [0.2], True, True),
             "30#0": ("B", "3", [50.0], True, True), "40#0": ("B", "4", [50.0], True, True)}
    view = NetView(edges=edges, passenger_links=links)
    for edge_id, (start, end, *_rest) in edges.items():
        view.incoming.setdefault(end, []).append(edge_id)
        view.outgoing.setdefault(start, []).append(edge_id)
    return view


def test_restriction_changes_find_a_join_that_lifts_a_ban_or_drops_the_only_turn() -> None:
    base = _restriction_view({"10#0": {"25"}, "25": {"30#0"}})
    ban = [{"id": "1", "restriction": "no_right_turn", "from": "25", "via": "B", "to": "40"}]
    only = [{"id": "2", "restriction": "only_straight_on", "from": "25", "via": "B", "to": "30"}]

    kept = _restriction_view({"10#0": {"30#0"}})
    lifted = _restriction_view({"10#0": {"30#0", "40#0"}})
    lost = _restriction_view({"10#0": set()})
    assert restriction_changes(base, kept, [["A", "B"]], ban + only) == []
    opened = restriction_changes(base, lifted, [["A", "B"]], ban + only)
    assert [(row["id"], row["status"]) for row in opened] == [("1", "newly_allowed"), ("2", "newly_allowed")]
    # Each row names the turn to delete; a row that lost its mandatory turn names none.
    assert [row["links"] for row in opened] == [[["10#0", "40#0"]], [["10#0", "40#0"]]]
    assert [(row["id"], row["status"], row["links"]) for row in restriction_changes(base, lost, [["A", "B"]], only)] == [
        ("2", "mandatory_turn_lost", [])]
    both = _restriction_view({"10#0": {"40#0"}})
    assert [(row["status"], row["links"]) for row in restriction_changes(base, both, [["A", "B"]], only)] == [
        ("newly_allowed", [])]
    # A via node outside every join is not compared.
    assert restriction_changes(base, lifted, [["X", "Y"]], ban) == []


def test_osm_turn_restrictions_keep_relations_with_one_via_node(tmp_path: Path) -> None:
    osm = tmp_path / "input.osm.xml"
    osm.write_text(
        '<osm><relation id="1"><member type="way" ref="10" role="from"/><member type="node" ref="5" role="via"/>'
        '<member type="way" ref="20" role="to"/><tag k="type" v="restriction"/><tag k="restriction" v="no_left_turn"/>'
        '</relation><relation id="2"><member type="way" ref="10" role="from"/><member type="way" ref="11" role="via"/>'
        '<member type="way" ref="20" role="to"/><tag k="type" v="restriction"/><tag k="restriction" v="no_u_turn"/>'
        '</relation></osm>', encoding="utf-8")

    assert osm_turn_restrictions(osm) == [
        {"id": "1", "restriction": "no_left_turn", "from": "10", "via": "5", "to": "20"}]


def test_split_junction_groups_attach_unsignalised_two_neighbour_nodes_only(monkeypatch) -> None:
    from astra_sumo.core import split_junctions

    # The rule is off by default; this is what it does when switched on.
    monkeypatch.setattr(split_junctions, "SPLIT_ATTACH_TWO_NEIGHBOUR_NODES", True)
    edges = {"jx": ("J", "X", [0.2], True, True), "xj": ("X", "J", [0.2], True, True),
             "js": ("J", "S", [0.3], True, True), "sj": ("S", "J", [0.3], True, True),
             "xa": ("X", "A", [80.0], True, True), "sb": ("S", "B", [80.0], True, True),
             "jc": ("J", "C", [80.0], True, True), "jd": ("J", "D", [80.0], True, True)}
    view = NetView(edges=edges, junctions={"J": ("priority", 0, 0), "X": ("priority", 5, 0),
                                           "S": ("traffic_light", -5, 0)},
                   controller_nodes={"S": {"S"}})
    # X is a way split inside J's polygon; S is a stop-line signal and keeps its own node.
    assert [row["nodes"] for row in split_junction_groups(view)["groups"]] == [["J", "X"]]


def _signal_beside_a_junction(gap_m: float, junction_type: str) -> NetView:
    """Junction J with arms A, B, C and a signal node S on its fourth arm, ``gap_m`` from J; D lies behind S."""
    edges = {"js": ("J", "S", [gap_m], True, True), "sj": ("S", "J", [gap_m], True, True),
             "sd": ("S", "D", [80.0], True, True), "ds": ("D", "S", [80.0], True, True)}
    for arm in "ABC":
        edges[f"j{arm}"] = ("J", arm, [80.0], True, True)
        edges[f"{arm}j"] = (arm, "J", [80.0], True, True)
    controllers = {"S": {"S"}} | ({"J": {"J"}} if junction_type == "traffic_light" else {})
    return NetView(edges=edges, junctions={"J": (junction_type, 0, 0), "S": ("traffic_light", 4, 0)},
                   controller_nodes=controllers)


def test_a_signal_closer_to_a_signalised_junction_than_a_car_is_long_joins_it() -> None:
    # No car can wait on 4 m between the stop-line signal and the junction signal: they are one junction.
    found = split_junction_groups(_signal_beside_a_junction(4.0, "traffic_light"))
    assert [row["nodes"] for row in found["groups"]] == [["J", "S"]]
    # 8 m hold a car: the two stay apart.
    assert split_junction_groups(_signal_beside_a_junction(8.0, "traffic_light"))["groups"] == []
    # Beside an unsignalised junction the signal stays apart, so the join does not signalise the junction.
    assert split_junction_groups(_signal_beside_a_junction(4.0, "priority"))["groups"] == []


def test_two_signals_in_a_row_closer_than_a_car_are_one_signal() -> None:
    # A stop line and a crossing 5 m apart on one road, each with its own controller.
    edges = {"st": ("S", "T", [5.0], True, True), "ts": ("T", "S", [5.0], True, True),
             "as": ("A", "S", [80.0], True, True), "sa": ("S", "A", [80.0], True, True),
             "tb": ("T", "B", [80.0], True, True), "bt": ("B", "T", [80.0], True, True)}
    view = NetView(edges=edges, junctions={"S": ("traffic_light", 0, 0), "T": ("traffic_light", 5, 0)},
                   controller_nodes={"S": {"S"}, "T": {"T"}})
    assert [row["nodes"] for row in split_junction_groups(view)["groups"]] == [["S", "T"]]


def test_a_group_wider_than_the_span_is_cut_at_its_longest_links() -> None:
    # Four junctions in a row, 40 m apart: A-B and C-D are linked by 0.2 m edges, B-C by a 6 m edge.
    edges = {}
    for start, end, length in (("A", "B", 0.2), ("B", "C", 6.0), ("C", "D", 0.2)):
        edges[f"{start}{end}"] = (start, end, [length], True, True)
        edges[f"{end}{start}"] = (end, start, [length], True, True)
    for node in "ABCD":
        for arm in "12":
            edges[f"{node}{arm}"] = (node, f"{node}{arm}", [80.0], True, True)
            edges[f"{arm}{node}"] = (f"{node}{arm}", node, [80.0], True, True)
    view = NetView(edges=edges, junctions={node: ("priority", 40 * index, 0) for index, node in enumerate("ABCD")},
                   controller_nodes={})
    found = split_junction_groups(view)
    # The whole chain is 120 m across; without the 6 m link its two halves fit.
    assert [row["reason"] for row in found["skipped"]] == ["group_too_wide"]
    assert [row["nodes"] for row in found["groups"]] == [["A", "B"], ["C", "D"]]


def test_a_node_only_the_join_reaches_over_an_edge_too_short_for_a_car_is_taken_in() -> None:
    # A and B are halves of one junction. A road leaves B, turns round at X and comes back over a 0.2 m edge;
    # Y is a side node 60 m off that other roads reach too.
    edges = {"ab": ("A", "B", [0.2], True, True), "ba": ("B", "A", [0.2], True, True),
             "bx": ("B", "X", [40.0], True, True), "xa": ("X", "A", [0.2], True, True),
             "by": ("B", "Y", [60.0], True, True), "yz": ("Y", "Z", [80.0], True, True)}
    for node, arms in (("A", "12"), ("B", "34")):
        for arm in arms:
            edges[f"{node}{arm}"] = (node, arm, [80.0], True, True)
            edges[f"{arm}{node}"] = (arm, node, [80.0], True, True)
    view = NetView(edges=edges, junctions={"A": ("priority", 0, 0), "B": ("priority", 10, 0),
                                           "X": ("priority", 5, 8), "Y": ("priority", 10, 60)},
                   controller_nodes={})
    found = split_junction_groups(view)
    assert [row["nodes"] for row in found["groups"]] == [["A", "B", "X"]]
    assert found["groups"][0]["approach_split_nodes"] == ["X"]


def test_junction_halves_closer_than_a_car_join_up_to_the_width_of_a_human_built_junction() -> None:
    def halves(apart_m: float) -> NetView:
        edges = {"ab": ("A", "B", [5.0], True, True), "ba": ("B", "A", [5.0], True, True)}
        for node, arms in (("A", "12"), ("B", "34")):
            for arm in arms:
                edges[f"{node}{arm}"] = (node, arm, [80.0], True, True)
                edges[f"{arm}{node}"] = (arm, node, [80.0], True, True)
        return NetView(edges=edges, junctions={"A": ("priority", 0, 0), "B": ("priority", apart_m, 0)},
                       controller_nodes={})

    assert [row["nodes"] for row in split_junction_groups(halves(60.0))["groups"]] == [["A", "B"]]
    assert split_junction_groups(halves(80.0))["groups"] == []


def test_split_junction_groups_leave_the_junctions_of_one_roundabout_apart(tmp_path: Path) -> None:
    # netconvert 1.27.1 crashes when join rows merge nodes of a roundabout it loaded from OSM.
    arms = {f"{node}{arm}": (node, f"{node}{arm}x", [50.0], True, True) for node in "AB" for arm in "12"}
    view = NetView(edges={"ab": ("A", "B", [0.2], True, True), **arms},
                   junctions={"A": ("priority", 0.0, 0.0), "B": ("priority", 1.0, 0.0)},
                   roundabouts=[frozenset({"A", "B", "C"})])
    found = split_junction_groups(view)
    assert found["groups"] == [] and [row["reason"] for row in found["skipped"]] == ["roundabout_ring_join"]
    net = tmp_path / "ring.net.xml"
    net.write_text('<net><junction id="A" type="priority" x="0" y="0"/><roundabout nodes="A B C" edges="e1 e2"/></net>',
                   encoding="utf-8")
    assert read_net(net).roundabouts == [frozenset({"A", "B", "C"})]


def test_pocket_nodes_find_a_turn_around_node_only_the_joined_junction_reaches() -> None:
    from astra_sumo.core.split_junctions import pocket_nodes

    def build(edges: dict[str, tuple[str, str, float]]) -> NetView:
        view = NetView(edges={key: (start, end, [length], True, True) for key, (start, end, length) in edges.items()})
        for key, (start, end, _) in edges.items():
            view.outgoing.setdefault(start, []).append(key)
            view.incoming.setdefault(end, []).append(key)
        return view

    joined = {"jp": ("J", "P", 0.2), "pj": ("P", "J", 0.2), "jx": ("J", "X", 30.0), "xj": ("X", "J", 30.0),
              "xy": ("X", "Y", 30.0)}
    assert pocket_nodes(build(joined), "J", 1.0) == {"P"}
    # Long pocket edges store a car; a node with a way on (X) is no pocket.
    assert pocket_nodes(build({**joined, "jp": ("J", "P", 5.5), "pj": ("P", "J", 5.5)}), "J", 1.0) == set()
    assert pocket_nodes(build({**joined, "py": ("P", "Y", 30.0)}), "J", 1.0) == set()
    # The end of a footway inside the junction stops no vehicle: 31 joins in Hamburg and 43 in Zurich fell to such nodes.
    footway = build(joined)
    footway.edges.update({key: ("J", "P", [0.2], False, False) if key == "jp" else ("P", "J", [0.2], False, False) for key in ("jp", "pj")})
    assert pocket_nodes(footway, "J", 1.0) == set()


def test_a_later_group_becomes_one_join_with_the_earlier_joins_it_contains() -> None:
    from astra_sumo.core.split_junctions import merge_with_earlier_joins

    west, east, far = ["a", "b"], ["c", "d", "e", "f", "g"], ["x", "y"]
    joins = [west, east, far]
    groups = [
        [cluster_id(west), cluster_id(east), "n"],  # two halves of one intersection and a node between them
        ["p", "q"],  # no earlier join: left to the caller
        [cluster_id(far), "cluster_made_by_netconvert"],  # a cluster no join made: stays out
        [cluster_id(east), "z"],  # its join was taken by the first group: stays out
    ]
    left, wholes, parts = merge_with_earlier_joins(groups, joins)
    assert wholes == [["a", "b", "c", "d", "e", "f", "g", "n"]]
    assert left == [far] and joins == [west, east, far]  # the caller's list is not changed
    assert parts == {cluster_id(wholes[0]): [west, east]}  # what to fall back to when the guard drops the join

    # A merged group that was dropped before does not come back.
    dropped = {frozenset(wholes[0])}
    assert merge_with_earlier_joins(groups[:1], joins, dropped) == (joins, [], {})


def test_crossing_green_joins_flags_crossing_full_green_streams_and_ignores_merges_and_yielding(tmp_path: Path) -> None:
    from astra_sumo.core.split_junctions import crossing_green_joins

    net_file = tmp_path / "crossing.net.xml"
    net_file.write_text(
        '<net>\n'
        '  <edge id=":cluster_X_Y_0" function="internal"><lane id=":cluster_X_Y_0_0" index="0" allow="passenger" shape="0,0 10,10"/></edge>\n'
        '  <edge id=":cluster_X_Y_1" function="internal"><lane id=":cluster_X_Y_1_0" index="0" allow="passenger" shape="0,10 10,0"/></edge>\n'
        '  <edge id=":cluster_Y_Z_0" function="internal"><lane id=":cluster_Y_Z_0_0" index="0" allow="passenger" shape="0,0 10,10"/></edge>\n'
        '  <edge id=":cluster_Y_Z_1" function="internal"><lane id=":cluster_Y_Z_1_0" index="0" allow="passenger" shape="0,10 10,0"/></edge>\n'
        '  <edge id=":cluster_M_N_0" function="internal"><lane id=":cluster_M_N_0_0" index="0" allow="passenger" shape="0,0 10,5"/></edge>\n'
        '  <edge id=":cluster_M_N_1" function="internal"><lane id=":cluster_M_N_1_0" index="0" allow="passenger" shape="0,10 10,5"/></edge>\n'
        '  <edge id=":cluster_F_G_0" function="internal"><lane id=":cluster_F_G_0_0" index="0" allow="passenger" shape="0,0 10,10"/></edge>\n'
        '  <edge id=":cluster_F_G_1" function="internal"><lane id=":cluster_F_G_1_0" index="0" allow="passenger" shape="0,10 10,0"/></edge>\n'
        '  <tlLogic id="cluster_X_Y" type="actuated" programID="0" offset="0"><phase duration="30" state="GG"/></tlLogic>\n'
        '  <tlLogic id="cluster_Y_Z" type="actuated" programID="0" offset="0"><phase duration="30" state="Gg"/></tlLogic>\n'
        '  <tlLogic id="cluster_M_N" type="actuated" programID="0" offset="0"><phase duration="30" state="GG"/></tlLogic>\n'
        '  <tlLogic id="cluster_F_G" type="actuated" programID="0" offset="0"><phase duration="30" state="GG"/></tlLogic>\n'
        '  <connection from="e1" to="o1" via=":cluster_X_Y_0_0" tl="cluster_X_Y" linkIndex="0"/>\n'
        '  <connection from="e2" to="o2" via=":cluster_X_Y_1_0" tl="cluster_X_Y" linkIndex="1"/>\n'
        '  <connection from="e3" to="o3" via=":cluster_Y_Z_0_0" tl="cluster_Y_Z" linkIndex="0"/>\n'
        '  <connection from="e4" to="o4" via=":cluster_Y_Z_1_0" tl="cluster_Y_Z" linkIndex="1"/>\n'
        '  <connection from="e5" to="o5" via=":cluster_M_N_0_0" tl="cluster_M_N" linkIndex="0"/>\n'
        '  <connection from="e6" to="o5" via=":cluster_M_N_1_0" tl="cluster_M_N" linkIndex="1"/>\n'
        '  <connection from="e7" to="o6" via=":cluster_F_G_0_0" tl="cluster_F_G" linkIndex="0"/>\n'
        '  <connection from="e7" to="o7" via=":cluster_F_G_1_0" tl="cluster_F_G" linkIndex="1"/>\n'
        '</net>\n',
        encoding="utf-8",
    )
    assert crossing_green_joins(net_file, ["cluster_X_Y", "cluster_Y_Z", "cluster_M_N", "cluster_F_G"]) == {
        "cluster_X_Y": [[0, 1]],
    }
