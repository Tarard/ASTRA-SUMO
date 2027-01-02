"""One junction, one light, on small networks built by netconvert. Nodes have numbers, as in a network from OpenStreetMap."""

from __future__ import annotations

from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.candidate_contracts import file_sha256
from astra_sumo.core.command_runner import run_command
from astra_sumo.core import junction_lights
from astra_sumo.core.junction_lights import one_light_per_junction, plan_lights_again, settle_waiting_places
from native_sumo import start_sumo

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

WEST, EAST, SOUTH, NORTH = "1", "9", "5", "6"


def _net(tmp_path: Path, nodes: dict[str, tuple[int, int]], roads: list[str], lit: set[str], *, rights: dict[str, str] | None = None) -> Path:
    """A network whose roads are written as "from-to"; the nodes in ``lit`` have lights."""
    files = {
        "nod": "<nodes>" + "".join(f'<node id="{name}" x="{x}" y="{y}" type="{"traffic_light" if name in lit else "priority"}"/>'
                                   for name, (x, y) in nodes.items()) + "</nodes>",
        "edg": "<edges>" + "".join(f'<edge id="{road}" from="{road.split("-")[0]}" to="{road.split("-")[1]}" numLanes="1" speed="13.89" '
                                   f'{(rights or {}).get(road, "")}/>' for road in roads) + "</edges>"}
    for kind, text in files.items():
        (tmp_path / f"net.{kind}.xml").write_text(text)
    net = tmp_path / "net.net.xml"
    done = run_command(["netconvert", "-n", str(tmp_path / "net.nod.xml"), "-e", str(tmp_path / "net.edg.xml"),
                        "--tls.default-type", "actuated", "--no-turnarounds", "true", "-o", str(net)])
    assert done.returncode == 0, done.stderr
    return net


def _osm(tmp_path: Path, stop_lines: set[str] = frozenset(), *, rails: dict[str, str] | None = None,
         streets: dict[str, dict[str, str]] | None = None, crossings: list[list[str]] | None = None) -> Path:
    """A map with signals, railway nodes, foot crossings and, for the roads of the network, the tags of their ways."""
    def tags(rows: dict[str, str]) -> str:
        return "".join(f'<tag k="{key}" v="{value}"/>' for key, value in rows.items())

    path = tmp_path / "map.osm.xml"
    nodes = [*((node, {"highway": "traffic_signals"}) for node in sorted(stop_lines)),
             *((node, {"railway": kind}) for node, kind in (rails or {}).items())]
    path.write_text("<osm>" + "".join(f'<node id="{node}" lat="0" lon="0">{tags(rows)}</node>' for node, rows in nodes)
        + "".join(f'<way id="{road}">{tags({"highway": "primary", **rows})}</way>' for road, rows in (streets or {}).items())
        + "".join(f'<way id="foot{number}">{"".join(f"""<nd ref="{node}"/>""" for node in row)}{tags({"highway": "footway", "footway": "crossing"})}</way>'
                  for number, row in enumerate(crossings or [])) + "</osm>")
    return path


def _with_programs(net: Path, programs: dict[str, list[tuple[float, str]]]) -> Path:
    """The same network with other stages, all of fixed length."""
    tree = ET.parse(net)
    for logic in tree.getroot().findall("tlLogic"):
        if logic.get("id") in programs:
            for phase in logic.findall("phase"):
                logic.remove(phase)
            for seconds, state in programs[logic.get("id")]:
                ET.SubElement(logic, "phase", duration=str(seconds), state=state)
    tree.write(net)
    return net


def _programs(net: Path) -> dict[str, list[tuple[float, str]]]:
    return {logic.get("id"): [(float(phase.get("duration")), phase.get("state")) for phase in logic.findall("phase")]
            for logic in ET.parse(net).getroot().findall("tlLogic")}


def _links(net: Path) -> dict[tuple[str, str], tuple[str, int]]:
    return {(row.get("from"), row.get("to")): (row.get("tl"), int(row.get("linkIndex")))
            for row in ET.parse(net).getroot().findall("connection") if row.get("tl")}


def _green_runs(net: Path, flows: list[tuple[str, str, int]], turn: tuple[str, str], tmp_path: Path) -> list[int]:
    """How many seconds each green of a turn lasts in a run of 900 s with these flows (from, to, seconds between two cars)."""
    routes = tmp_path / "cars.rou.xml"
    routes.write_text("<routes>" + "".join(f'<flow id="{number}" from="{start}" to="{end}" begin="0" end="900" period="{period}"/>'
                                           for number, (start, end, period) in enumerate(flows)) + "</routes>")
    tl, index = _links(net)[turn]
    sumo = start_sumo(["sumo", "-n", str(net), "-r", str(routes), "--no-step-log", "--no-warnings"], label=str(net))
    try:
        letters = []
        for _ in range(900):
            sumo.simulationStep()
            letters.append("1" if sumo.trafficlight.getRedYellowGreenState(tl)[index] in "Gg" else "0")
    finally:
        sumo.close()
    # The first and the last green may be cut off.
    return [len(part) for part in "".join(letters).strip("1").split("0") if part]


def _share(net: Path, turn: tuple[str, str]) -> float:
    """The share of the cycle in which a turn has green, as written."""
    tl, index = _links(net)[turn]
    rows = _programs(net)[tl]
    return sum(seconds for seconds, state in rows if state[index] in "Gg") / sum(seconds for seconds, _state in rows)


def _rest(net: Path) -> list[str]:
    """Everything but the programs and the numbers of the links."""
    root = ET.parse(net).getroot()
    for logic in root.findall("tlLogic"):
        root.remove(logic)
    for row in root.findall("connection"):
        row.attrib.pop("tl", None)
        row.attrib.pop("linkIndex", None)
    return [ET.canonicalize(ET.tostring(element, encoding="unicode"), strip_text=True) for element in root]


def _junction_and_crossing(tmp_path: Path, metres: int, **options) -> Path:
    """A road from west to east and back, a side road from the south at node 2, and a light at node 3 behind it."""
    return _net(tmp_path, {WEST: (0, 0), "2": (400, 0), "3": (400 + metres, 0), EAST: (900, 0), SOUTH: (400, -300)},
                ["1-2", "2-3", "3-9", "9-3", "3-2", "2-1", "5-2"], {"2", "3"}, **options)


def test_the_crossing_beside_a_junction_goes_into_its_light_and_stays_open(tmp_path: Path) -> None:
    net = _junction_and_crossing(tmp_path, 25)
    before, osm = file_sha256(net), _osm(tmp_path, {"3"})
    report = one_light_per_junction(net, osm, tmp_path / "out" / "joined.net.xml")
    joined = Path(report["file"])
    assert (report["status"], report["lights_before"], report["lights_after"]) == ("measured", 2, 1)
    assert (report["lights_open_in_every_stage"], report["junction_lights_together"], report["left_open"]) == (1, [], [])
    assert set(_programs(joined)) == {"2"} and {tl for tl, _index in _links(joined).values()} == {"2"}
    assert _share(joined, ("2-3", "3-9")) == _share(joined, ("9-3", "3-2")) == 1.0
    for turn in (("1-2", "2-3"), ("3-2", "2-1"), ("5-2", "2-3"), ("5-2", "2-1")):
        assert _share(joined, turn) == _share(net, turn)
    # Nothing else differs, and the network given is as it was.
    assert _rest(joined) == _rest(net) and file_sha256(net) == before


def test_a_light_far_from_the_junction_keeps_its_program(tmp_path: Path) -> None:
    report = one_light_per_junction(_junction_and_crossing(tmp_path, 80), _osm(tmp_path), tmp_path / "joined.net.xml")
    assert (report["status"], report["file"], report["lights_after"]) == ("no_effect", None, 2)
    assert not (tmp_path / "joined.net.xml").exists()


def test_a_road_for_buses_across_makes_it_a_junction_light(tmp_path: Path) -> None:
    """Buses cross the cars there: the light may not stay open."""
    net = _net(tmp_path, {WEST: (0, 0), "2": (400, 0), "3": (425, 0), EAST: (900, 0), SOUTH: (400, -300), "7": (425, -300), "8": (425, 300)},
               ["1-2", "2-3", "3-9", "5-2", "7-3", "3-8"], {"2", "3"}, rights={"7-3": 'allow="bus"', "3-8": 'allow="bus"'})
    report = one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")
    assert report["lights_open_in_every_stage"] == 0 and len(report["junction_lights_together"]) == 1
    joined = Path(report["file"])
    for turn in (("2-3", "3-9"), ("7-3", "3-8")):
        assert 0.0 < _share(joined, turn) < 1.0 and _share(joined, turn) == pytest.approx(_share(net, turn), abs=0.012)
    (tl, one), (_tl, other) = _links(joined)[("2-3", "3-9")], _links(joined)[("7-3", "3-8")]
    assert not any(state[one] in "Gg" and state[other] in "Gg" for _seconds, state in _programs(joined)[tl])


def _two_junctions(tmp_path: Path, metres: int = 25, roads_back: list[str] | None = None) -> Path:
    """From west to east past a side road from the south at node 2 and one from the north at node 3, some metres behind it."""
    east = 400 + metres
    return _net(tmp_path, {WEST: (0, 0), "2": (400, 0), "3": (east, 0), EAST: (900, 0), SOUTH: (400, -300), NORTH: (east, 300)},
                ["1-2", "2-3", "3-9", "5-2", "6-3", *(roads_back or [])], {"2", "3"})


BACK = ["9-3", "3-2", "2-1"]


@pytest.mark.parametrize(("metres", "roads_back", "together"), [(25, [], True), (35, BACK, False), (18, BACK, True), (41, [], False)])
def test_pieces_of_one_junction_have_one_way_roads_between_them(tmp_path: Path, metres: int, roads_back: list[str], together: bool) -> None:
    """Where cars drive both ways between two junctions of a street, each keeps its light unless they touch; the report names them."""
    net = _two_junctions(tmp_path, metres, roads_back)
    report = one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")
    assert report["lights_after"] == (1 if together else 2)
    named = [(row["light"], row["near"], row["reason"]) for row in report["left_open"]]
    assert named == ([] if together else [("2", "3", "maybe_two_junctions")])


def test_lights_under_one_controller_are_not_named_as_apart(tmp_path: Path) -> None:
    """Node 4 is 50 m from node 2, which no rule would join, but node 3 stands between them and makes the three one place."""
    net = _net(tmp_path, {WEST: (0, 0), "2": (400, 0), "3": (425, 0), "4": (450, 0), EAST: (900, 0), SOUTH: (400, -300), NORTH: (425, 300), "7": (450, -300)},
               ["1-2", "2-3", "3-4", "4-9", "5-2", "6-3", "7-4"], {"2", "3", "4"})
    report = one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml", near_m=60)
    assert report["lights_after"] == 1 and report["left_open"] == []


def test_two_junctions_far_apart_are_not_named(tmp_path: Path) -> None:
    assert one_light_per_junction(_two_junctions(tmp_path, 80, BACK), _osm(tmp_path), tmp_path / "joined.net.xml")["left_open"] == []


def test_no_green_of_a_light_gets_a_shorter_limit(tmp_path: Path) -> None:
    """A loaded road could hold its green for up to 50 s before. In the joint program it still can, and no green starts shorter
    than the shortest one before."""
    net = _two_junctions(tmp_path)
    joined = Path(one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")["file"])

    def limits(file: Path, turn: tuple[str, str]) -> tuple[float, float]:
        tl, index = _links(file)[turn]
        rows = [(float(phase.get("minDur", phase.get("duration"))), float(phase.get("maxDur", phase.get("duration"))))
                for logic in ET.parse(file).getroot().findall("tlLogic") if logic.get("id") == tl
                for phase in logic.findall("phase") if phase.get("state")[index] in "Gg"]
        return sum(row[0] for row in rows), sum(row[1] for row in rows)

    for turn in (("1-2", "2-3"), ("5-2", "2-3"), ("2-3", "3-9"), ("6-3", "3-9")):
        (shortest, longest), (least, most) = limits(net, turn), limits(joined, turn)
        assert least >= shortest and most >= longest


def test_two_junctions_close_together_run_on_one_clock_and_still_follow_the_cars(tmp_path: Path) -> None:
    net = _two_junctions(tmp_path)
    report = one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")
    joined = Path(report["file"])
    [row] = report["junction_lights_together"]
    assert report["lights_after"] == 1 and set(row["starts_later_by_s"]) == {"2", "3"}
    [share] = row["green_of_use_on_the_way_that_fares_worst"].values()
    assert share["one_clock"] >= junction_lights.KEPT * share["two_clocks"]
    for turn in (("1-2", "2-3"), ("5-2", "2-3"), ("2-3", "3-9"), ("6-3", "3-9")):
        assert _share(joined, turn) == pytest.approx(_share(net, turn), abs=0.012)
    # Both roads that lead into the piece between find the second stop line open for their share of its green: neither gives way to the other.
    [states] = _programs(joined).values()
    seconds = [state for length, state in states for _ in range(round(length))]
    links = _links(joined)
    onward = links[("2-3", "3-9")][1]
    open_for = [sum(state[links[(road, "2-3")][1]] in "Gg" and seconds[(second + 4) % len(seconds)][onward] in "Gg"
                    for second, state in enumerate(seconds)) for road in ("1-2", "5-2")]
    assert min(open_for) >= 0.4 * sum(open_for)


def test_the_joint_program_still_follows_the_cars(tmp_path: Path) -> None:
    """Nobody comes from the sides: their greens end early, as they did at each of the two lights."""
    joined = Path(one_light_per_junction(_two_junctions(tmp_path), _osm(tmp_path), tmp_path / "joined.net.xml")["file"])
    for side in (("5-2", "2-3"), ("6-3", "3-9")):
        assert max(_green_runs(joined, [("1-2", "3-9", 3)], side, tmp_path)) < _share(joined, side) * 90 - 20


def test_a_short_green_keeps_a_stage_to_grow_in(tmp_path: Path) -> None:
    """The 6 s of node 2 could vanish behind the yellow and the red of node 3: then it would be 6 s long for any queue."""
    net = _two_junctions(tmp_path)
    follow = {"minDur": "5", "maxDur": "50"}
    tree = ET.parse(net)
    for logic in tree.getroot().findall("tlLogic"):
        for phase in logic.findall("phase"):
            logic.remove(phase)
        rows = {"2": [(70, "G", "r", follow), (4, "y", "r", {}), (6, "r", "G", follow), (10, "r", "y", {})],
                "3": [(70, "G", "r", follow), (4, "y", "r", {}), (6, "r", "r", {}), (10, "r", "G", {})]}[logic.get("id")]
        first = _links(net)[("1-2", "2-3") if logic.get("id") == "2" else ("2-3", "3-9")][1]
        for seconds, main, side, more in rows:
            ET.SubElement(logic, "phase", duration=str(seconds), state=main + side if first == 0 else side + main, **more)
    tree.write(net)
    report = one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")
    [row] = report["junction_lights_together"]
    assert row["greens_that_no_longer_follow_the_cars"] == []
    tl, index = _links(Path(report["file"]))[("5-2", "2-3")]
    longest = sum(float(phase.get("maxDur", phase.get("duration"))) for logic in ET.parse(report["file"]).getroot().findall("tlLogic")
                  if logic.get("id") == tl for phase in logic.findall("phase") if phase.get("state")[index] in "Gg")
    assert longest >= 50


def test_junctions_stay_apart_where_one_clock_would_starve_a_road(tmp_path: Path) -> None:
    """Three roads lead into the piece between, one after the other, and its second stop line is open for a third of the cycle. On one clock that
    is always the same road's third; on two clocks each has its turn."""
    net = _net(tmp_path, {WEST: (0, 0), "2": (400, 0), "3": (425, 0), EAST: (900, 0), SOUTH: (400, -300), "7": (400, 300), NORTH: (425, 300)},
               ["1-2", "2-3", "3-9", "5-2", "7-2", "6-3"], {"2", "3"})
    links = _links(net)
    into = {road: links[(road, "2-3")][1] for road in ("1-2", "5-2", "7-2")}
    onward = links[("2-3", "3-9")][1]
    _with_programs(net, {"2": [(30, "".join("G" if index == green else "r" for index in range(3))) for green in into.values()],
                         "3": [(30, "".join("G" if index == onward else "r" for index in range(2))),
                               (60, "".join("r" if index == onward else "G" for index in range(2)))]})
    report = one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")
    assert report["status"] == "no_effect"
    assert [(row["light"], row["near"], row["reason"]) for row in report["left_open"]] == [("2", "3", "one_clock_does_not_help")]


def test_junctions_with_different_cycles_stay_apart(tmp_path: Path) -> None:
    net = _with_programs(_two_junctions(tmp_path), {"2": [(30, "Gr"), (30, "rG")], "3": [(45, "Gr"), (45, "rG")]})
    report = one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")
    assert report["status"] == "no_effect"
    assert [(row["light"], row["near"], row["reason"]) for row in report["left_open"]] == [("2", "3", "another_cycle")]


@pytest.mark.parametrize("step", [1, 3])
def test_the_starts_of_a_ring_of_lights_are_the_best_of_all(step: int) -> None:
    """One light after the other is taken out; the result is that of trying every combination."""
    from itertools import product

    import numpy as np

    numbers, cycle = np.random.default_rng(3), 12
    between = {pair: junction_lights._Between([(numbers.uniform(0, 10, cycle), 10) for _way in range(2)], numbers.integers(0, 2, cycle))
               for pair in ("ab", "bc", "cd", "da")}
    between = {tuple(pair): row for pair, row in between.items()}

    def cost(shift: dict[str, int]) -> tuple[float, int, float]:
        at = [(row, (shift[one] - shift[other]) % cycle) for (one, other), row in between.items()]
        return (round(sum(float(row.lacks()[seconds]) for row, seconds in at), 5), sum(int(row.stuck[seconds]) for row, seconds in at),
                round(sum(float(row.unserved()[seconds]) for row, seconds in at), 5))

    found = junction_lights._best_shifts(list("abcd"), between, cycle, step)
    assert cost(found) == min(cost(dict(zip("abcd", (0, *rest)))) for rest in product(range(0, cycle, step), repeat=3))


def test_lights_that_hang_together_too_closely_are_searched_in_wider_steps(monkeypatch) -> None:
    import numpy as np

    row = junction_lights._Between([(np.arange(12.0), 12)], np.zeros(12))
    monkeypatch.setattr(junction_lights, "_TABLE_LIMIT", 40)
    between = {("a", "b"): row, ("b", "c"): row, ("c", "a"): row}
    assert junction_lights._best_shifts(["a", "b", "c"], between, 12, 1) is None
    assert set(junction_lights._shifts(["a", "b", "c"], between, 12)) == {"a", "b", "c"}


@pytest.mark.parametrize("stop_line", [True, False])
def test_a_second_stop_line_on_the_way_to_another_light_is_left_to_the_user(tmp_path: Path, stop_line: bool) -> None:
    """Node 3 stands behind junction 2; the light at 4, farther on, is not the junction's. With a stop line of its own on the map
    nobody can say to which of the two node 3 belongs."""
    net = _net(tmp_path, {WEST: (0, 0), "2": (400, 0), "3": (425, 0), "4": (470, 0), EAST: (900, 0), SOUTH: (400, -300), NORTH: (470, 300)},
               ["1-2", "2-3", "3-4", "4-9", "5-2", "6-4"], {"2", "3", "4"})
    report = one_light_per_junction(net, _osm(tmp_path, {"3"} if stop_line else set()), tmp_path / "joined.net.xml")
    if stop_line:
        assert report["status"] == "no_effect"
        assert report["left_open"] == [{"light": "3", "near": "2", "metres": pytest.approx(25, abs=12), "before": ["4"],
                                        "reason": "a_stop_line_of_its_own_before_another_light"}]
    else:
        assert report["left_open"] == [] and set(_programs(Path(report["file"]))) == {"2", "4"}


def test_two_crossings_without_a_junction_change_together(tmp_path: Path) -> None:
    net = _net(tmp_path, {WEST: (0, 0), "2": (400, 0), "3": (425, 0), EAST: (900, 0)},
               ["1-2", "2-3", "3-9", "9-3", "3-2", "2-1"], {"2", "3"})
    report = one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")
    joined = Path(report["file"])
    assert (report["lights_after"], report["lights_open_in_every_stage"]) == (1, 0)
    [rows] = _programs(joined).values()
    assert all(len(set(state)) == 1 for _seconds, state in rows) and {state[0] for _seconds, state in rows} == {"G", "y", "r"}
    assert _share(joined, ("1-2", "2-3")) == _share(net, ("1-2", "2-3")) == _share(joined, ("2-3", "3-9"))


def _crossings_in_a_row(tmp_path: Path, programs: dict[str, list[tuple[float, str]]]) -> Path:
    """Lights at 2, 3 and 4 on a plain road, 25 m apart, each with its own program."""
    net = _net(tmp_path, {WEST: (0, 0), "2": (400, 0), "3": (425, 0), "4": (450, 0), EAST: (900, 0)}, ["1-2", "2-3", "3-4", "4-9"], set("234"))
    return _with_programs(net, programs)


def test_crossings_that_go_together_take_the_program_with_the_most_green_for_cars(tmp_path: Path) -> None:
    """More stages do not make a program a better one for cars, and a light that never stops anyone goes on doing so."""
    net = _crossings_in_a_row(tmp_path, {"2": [(70, "G"), (3, "y"), (7, "r"), (5, "r"), (5, "r")], "3": [(82, "G"), (3, "y"), (5, "r")], "4": [(90, "G")]})
    report = one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")
    joined = Path(report["file"])
    assert report["lights_after"] == 1 and _share(joined, ("3-4", "4-9")) == 1.0
    assert _share(joined, ("1-2", "2-3")) == _share(joined, ("2-3", "3-4")) == pytest.approx(82 / 90)
    # Where the two close, they close together.
    [states] = _programs(joined).values()
    one, other = _links(joined)[("1-2", "2-3")][1], _links(joined)[("2-3", "3-4")][1]
    assert all(state[one] == state[other] for _seconds, state in states)


def test_planning_the_programs_again_keeps_the_lights_together(tmp_path: Path) -> None:
    """netconvert alone would plan one program for all nodes of the joint controller."""
    net = _two_junctions(tmp_path)
    joined = Path(one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")["file"])
    before = file_sha256(joined)
    done = plan_lights_again(joined, tmp_path / "again.net.xml", timeout_seconds=60)
    assert done.status == "pass" and file_sha256(joined) == before
    assert _programs(tmp_path / "again.net.xml") == _programs(joined) and _links(tmp_path / "again.net.xml") == _links(joined)
    assert not list(tmp_path.glob("*.apart.xml"))
    # A network without joint lights is planned as before.
    assert plan_lights_again(net, tmp_path / "plain.net.xml", timeout_seconds=60).status == "pass"
    assert _programs(tmp_path / "plain.net.xml") == _programs(net)


def test_a_twin_keeps_the_lights_together_when_it_plans_the_programs_again(tmp_path: Path) -> None:
    """One stage that serves nobody makes the twin plan all programs of the network again."""
    from astra_sumo.core.twin_supply import replanned_network

    net = _two_junctions(tmp_path)
    joined = Path(one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")["file"])
    programs = _programs(joined)
    tree = ET.parse(joined)
    logic = tree.getroot().find("tlLogic")
    phase = ET.Element("phase", duration="20", state="r" * len(logic.find("phase").get("state")))
    logic.insert(len(logic.findall("phase")), phase)
    tree.write(joined)
    report = replanned_network(joined, tmp_path / "again.net.xml")
    assert (report["status"], report["controllers"]) == ("measured", 1)
    assert _programs(tmp_path / "again.net.xml") == programs


def _slanting_junction(tmp_path: Path, *options: str) -> Path:
    """Two nodes on a slant joined to one junction with a light: cars that turn left wait on the way of those they let go."""
    nodes = {"p": (0, 0), "q": (7, -7), "w": (-200, 0), "n": (158, 123), "e": (205, -35), "s": (-21, -205)}
    roads = {"west": "w-p", "mid": "p-q", "east": "q-e", "north": "n-p", "south": "s-q"}
    (tmp_path / "in.nod.xml").write_text("<nodes>" + "".join(
        f'<node id="{name}" x="{x}" y="{y}" type="{"traffic_light" if name in "pq" else "priority"}"/>' for name, (x, y) in nodes.items())
        + '<join nodes="p q"/></nodes>')
    (tmp_path / "in.edg.xml").write_text("<edges>" + "".join(
        f'<edge id="{sign}{name}" from="{row[0]}" to="{row[1]}" numLanes="1" speed="13.89" disallow="pedestrian"/>'
        for name, road in roads.items() for sign, row in (("", road.split("-")), ("-", road.split("-")[::-1]))) + "</edges>")
    net = tmp_path / "in.net.xml"
    done = run_command(["netconvert", "-n", str(tmp_path / "in.nod.xml"), "-e", str(tmp_path / "in.edg.xml"), "--no-turnarounds", "true", *options,
                        "-o", str(net)])
    assert done.returncode == 0, done.stderr
    return net


def _told_to_wait(net: Path) -> set[str]:
    """The places inside junctions where cars wait that are written into the file."""
    return {link.get("contPos") for link in ET.parse(net).getroot().iter("connection") if link.get("contPos")}


def test_who_waits_inside_a_junction_is_looked_at_again_when_the_lights_are_planned_again(tmp_path: Path) -> None:
    """netconvert sets the places where cars wait anew with every light it plans, and some of them lie in the way of cars with green."""
    from astra_sumo.core.twin_supply import replanned_network

    net = _slanting_junction(tmp_path)
    assert plan_lights_again(net, tmp_path / "planned.net.xml", timeout_seconds=60).status == "pass"
    planned = tmp_path / "planned.net.xml"
    programs, links = _programs(planned), _links(planned)
    report = settle_waiting_places(planned, timeout_seconds=60)
    assert report["status"] == "measured" and report["places_moved_back"] + report["wait_at_the_stop_line"] == len(_told_to_wait(planned)) > 0
    assert (_programs(planned), _links(planned)) == (programs, links)
    was = file_sha256(planned)
    assert settle_waiting_places(planned, timeout_seconds=60)["status"] == "no_effect" and file_sha256(planned) == was
    assert not list(tmp_path.glob("*.waiting*"))
    # The step that plans the lights of a network for cars does it by itself. It plans only where a stage serves nobody.
    tree = ET.parse(net)
    logic = tree.getroot().find("tlLogic")
    logic.insert(0, ET.Element("phase", duration="20", state="r" * len(logic.find("phase").get("state"))))
    tree.write(net)
    again = replanned_network(net, tmp_path / "again.net.xml")
    assert again["waiting_places"]["status"] == "measured" and _told_to_wait(Path(again["file"])) == _told_to_wait(planned)


def test_places_where_cars_wait_stay_in_a_network_with_cycle_lanes_and_where_a_program_would_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from astra_sumo.core.car_network import waiting

    for name, options in (("cycle", ("--bikelanes.guess", "true")), ("cars", ())):
        (tmp_path / name).mkdir()
        net = _slanting_junction(tmp_path / name, *options)
        was = file_sha256(net)
        if name == "cars":
            def another_program(given: object) -> dict[str, str]:
                given.root.find("tlLogic").find("phase").set("duration", "1")
                return {"status": "measured"}

            monkeypatch.setattr(waiting, "clear_the_waiting_places", another_program)
        report = settle_waiting_places(net, timeout_seconds=60)
        assert (report["status"], report["reason"]) == {
            "cycle": ("no_effect", "the_network_has_lanes_for_walkers_or_cycles"), "cars": ("blocked", "a_program_or_a_prohibition_changed")}[name]
        assert file_sha256(net) == was


def test_a_counted_flow_is_set_against_the_junction_and_not_against_the_open_light(tmp_path: Path) -> None:
    import sumolib

    from astra_sumo.core.twin_capacity import signal_capacity_check

    net = _junction_and_crossing(tmp_path, 25)
    joined = Path(one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")["file"])
    for file, stop_line in ((net, "9-3"), (joined, "3-2")):
        report = signal_capacity_check(sumolib.net.readNet(str(file), withInternal=False), file, {"d": 500.0}, {"d": "9-3"})
        assert [row["signal_edge"] for row in report["approaches"]] == [stop_line]


def test_without_a_map_a_light_behind_the_junction_counts_as_a_stop_line(tmp_path: Path) -> None:
    net = _net(tmp_path, {WEST: (0, 0), "2": (400, 0), "3": (425, 0), "4": (470, 0), EAST: (900, 0), SOUTH: (400, -300), NORTH: (470, 300)},
               ["1-2", "2-3", "3-4", "4-9", "5-2", "6-4"], {"2", "3", "4"})
    assert [row["light"] for row in one_light_per_junction(net, None, tmp_path / "joined.net.xml")["left_open"]] == ["3"]


def test_a_crossing_behind_a_crossing_is_too_far_from_the_junction(tmp_path: Path) -> None:
    """Node 4 stands 25 m from the crossing at 3, which goes with junction 2, but 50 m from the junction: it is a stop of its own."""
    net = _net(tmp_path, {WEST: (0, 0), "2": (400, 0), "3": (425, 0), "4": (450, 0), EAST: (900, 0), SOUTH: (400, -300)},
               ["1-2", "2-3", "3-4", "4-9", "5-2"], {"2", "3", "4"})
    report = one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")
    joined = Path(report["file"])
    assert set(_programs(joined)) == {"2", "4"} and _programs(joined)["4"] == _programs(net)["4"]


@pytest.mark.parametrize(("kind", "keeps"), [("tram_level_crossing", True), ("level_crossing", True), ("tram_crossing", False)])
def test_a_light_where_the_road_crosses_a_tram_stays(tmp_path: Path, kind: str, keeps: bool) -> None:
    """A tram is no walker: it is there in the network for cars as well, and the cars must stop for it. ``tram_crossing`` is a
    place where walkers cross the tracks."""
    report = one_light_per_junction(_junction_and_crossing(tmp_path, 25), _osm(tmp_path, rails={"3": kind}), tmp_path / "joined.net.xml")
    assert report["lights_after"] == (2 if keeps else 1)
    assert [(row["light"], row["near"], row["reason"]) for row in report["left_open"]] == ([("3", "2", "on_a_railway")] if keeps else [])


@pytest.mark.parametrize(("metres", "keeps"), [(5, True), (30, False)])
def test_tracks_beside_the_light_are_found_by_their_place(tmp_path: Path, metres: int, keeps: bool) -> None:
    """The crossing of the tracks is a node of its own on the map, a few metres from the light."""
    net = _junction_and_crossing(tmp_path, 25)
    text = net.read_text()
    start = text.index("<location ")
    projected = '<location netOffset="-500000.00,-5900000.00" convBoundary="0,0,1,1" origBoundary="0,0,1,1" projParameter="+proj=utm +zone=32 +ellps=WGS84 +datum=WGS84 +units=m +no_defs"/>'
    net.write_text(text[:start] + projected + text[text.index("/>", start) + 2:])
    from pyproj import Transformer

    [outline] = [[tuple(map(float, point.split(","))) for point in row.get("shape").split()] for row in ET.parse(net).getroot().findall("junction")
                 if row.get("id") == "3"]
    x, y = sum(point[0] for point in outline) / len(outline), max(point[1] for point in outline)
    lon, lat = Transformer.from_crs("+proj=utm +zone=32 +datum=WGS84", "EPSG:4326", always_xy=True).transform(x + 500000, y + metres + 5900000)
    path = tmp_path / "map.osm.xml"
    path.write_text(f'<osm><node id="77" lat="{lat}" lon="{lon}"><tag k="railway" v="tram_level_crossing"/></node></osm>')
    report = one_light_per_junction(net, path, tmp_path / "joined.net.xml")
    assert report["lights_after"] == (2 if keeps else 1)


def test_a_light_at_which_cars_give_way_is_no_plain_light(tmp_path: Path) -> None:
    """Cars that wait for others at their green would lose the seconds in which the others stand, were the light always open."""
    net = _junction_and_crossing(tmp_path, 25)
    index = _links(net)[("9-3", "3-2")][1]
    _with_programs(net, {"3": [(seconds, state[:index] + state[index].replace("G", "g") + state[index + 1:])
                               for seconds, state in _programs(net)["3"]]})
    report = one_light_per_junction(net, _osm(tmp_path), tmp_path / "joined.net.xml")
    assert report["lights_open_in_every_stage"] == 0


def _road_beside(tmp_path: Path, roads: list[str]) -> Path:
    """Junction 2 and, 20 m north of it, a light at node 7 on another road; node 4 lies 60 m before the junction."""
    return _net(tmp_path, {WEST: (0, 0), "4": (340, 0), "2": (400, 0), EAST: (900, 0), SOUTH: (400, -300), "3": (0, 40), "7": (400, 20), "8": (900, 40)},
                ["1-4", "4-2", "2-9", "5-2", "7-8", *roads], {"2", "7"})


def test_a_slip_lane_keeps_its_light(tmp_path: Path) -> None:
    """The road of node 7 leaves the street before the junction: nobody drives from one light to the other. In Zurich the city has a
    controller of its own at such a place."""
    report = one_light_per_junction(_road_beside(tmp_path, ["4-7"]), _osm(tmp_path), tmp_path / "joined.net.xml")
    assert report["status"] == "no_effect"
    assert [(row["light"], row["near"], row["reason"]) for row in report["left_open"]] == [("7", "2", "not_connected")]


@pytest.mark.parametrize(("crossings", "together"), [([["2", "7"]], True), ([["2", "88"], ["7", "89"]], False)])
def test_one_foot_crossing_over_both_roads_makes_them_one_place(tmp_path: Path, crossings: list[list[str]], together: bool) -> None:
    """The other side of a street that changes its name at the junction."""
    streets = {"4-2": {"name": "Main Street"}, "3-7": {"name": "High Street"}, "7-8": {"name": "High Street"}}
    report = one_light_per_junction(_road_beside(tmp_path, ["3-7"]), _osm(tmp_path, streets=streets, crossings=crossings),
                                    tmp_path / "joined.net.xml")
    assert report["lights_after"] == (1 if together else 2)


def test_cars_at_the_open_light_do_not_hold_a_stage_of_the_junction(tmp_path: Path) -> None:
    joined = Path(one_light_per_junction(_road_beside(tmp_path, ["4-7"]), _osm(tmp_path, crossings=[["2", "7"]]),
                                         tmp_path / "joined.net.xml")["file"])
    # Nobody comes from the side road: its stage ends after its shortest green, although cars pass the open light at 7 all the time.
    assert max(_green_runs(joined, [("1-4", "7-8", 2)], ("5-2", "2-9"), tmp_path)) <= 7


@pytest.mark.parametrize(("other", "together"), [
    ({"name": "Main Street"}, True), ({"name": "High Street"}, False), ({"name": "Main Street", "layer": "1", "bridge": "yes"}, False)])
def test_a_road_without_a_way_to_the_junction_needs_its_name_and_its_level(tmp_path: Path, other: dict[str, str], together: bool) -> None:
    """The other side of a wide street belongs to the junction; a road that only passes by, or passes over it, does not."""
    streets = {"4-2": {"name": "Main Street"}, "3-7": other, "7-8": other}
    report = one_light_per_junction(_road_beside(tmp_path, ["3-7"]), _osm(tmp_path, streets=streets), tmp_path / "joined.net.xml")
    assert report["lights_after"] == (1 if together else 2)
    assert [(row["light"], row["near"], row["reason"]) for row in report["left_open"]] == ([] if together else [("7", "2", "not_connected")])
