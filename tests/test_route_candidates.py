"""Which drawn routes count as turning back or as a detour."""

from __future__ import annotations

import subprocess
from pathlib import Path

from astra_sumo.core.command_runner import resolve_sumo_program
from astra_sumo.core.twin_calibrators import (DETOUR_LIMIT, _comes_back, _destination_roads, _direct_routes, _edge_ends,
                                               _passes_through, _turns_back, _ways_between)


def test_a_road_that_goes_straight_on_between_two_junction_parts_is_no_turn_back(tmp_path: Path) -> None:
    # Two parts of one large junction: the road leaves part a for part b and comes back to part a, always heading east.
    (tmp_path / "n.nod.xml").write_text('<nodes><node id="a" x="0" y="0"/><node id="b" x="100" y="0"/></nodes>', encoding="utf-8")
    (tmp_path / "n.edg.xml").write_text(
        '<edges><edge id="there" from="a" to="b" numLanes="1" speed="14"/><edge id="back" from="b" to="a" numLanes="1" speed="14"/>'
        '<edge id="on" from="b" to="a" numLanes="1" speed="14" shape="110,0 130,0 130,60 -30,60 -30,0 -10,0"/></edges>', encoding="utf-8")
    subprocess.run([resolve_sumo_program("netconvert"), "-n", str(tmp_path / "n.nod.xml"), "-e", str(tmp_path / "n.edg.xml"), "-o", str(tmp_path / "n.net.xml")],
                   check=True, capture_output=True)
    ends = _edge_ends(tmp_path / "n.net.xml")
    assert ends["there"][:2] == ("a", "b") and ends["on"][:2] == ("b", "a")
    assert _turns_back(ends, "there", "back") and _turns_back(ends, "back", "there")
    assert not _turns_back(ends, "there", "on")
    assert not _turns_back(ends, "there", "unknown")


def _block(folder: Path) -> Path:
    """A main road with a block beside it, both directions everywhere, and a long way round to the same end."""
    nodes = {"w": (-600, 0), "a": (400, 0), "b": (500, 0), "e": (900, 0), "x": (1000, 0), "c": (400, 100), "d": (500, 100), "f": (400, 900), "g": (900, 900)}
    roads = [("w", "a"), ("a", "b"), ("b", "e"), ("a", "c"), ("c", "d"), ("d", "b"), ("c", "f"), ("f", "g"), ("g", "e"), ("e", "x")]
    (folder / "n.nod.xml").write_text("<nodes>" + "".join(f'<node id="{n}" x="{x}" y="{y}"/>' for n, (x, y) in nodes.items()) + "</nodes>", encoding="utf-8")
    (folder / "n.edg.xml").write_text("<edges>" + "".join(f'<edge id="{p}{q}" from="{p}" to="{q}" numLanes="1" speed="14"/>'
                                                       for x, y in roads for p, q in ((x, y), (y, x))) + "</edges>", encoding="utf-8")
    subprocess.run([resolve_sumo_program("netconvert"), "-n", str(folder / "n.nod.xml"), "-e", str(folder / "n.edg.xml"), "-o", str(folder / "n.net.xml")],
                   check=True, capture_output=True)
    return folder / "n.net.xml"


def test_routes_round_a_block_and_long_ways_are_left_out_but_no_counted_road_loses_its_last_route(tmp_path: Path) -> None:
    net = _block(tmp_path)
    ends = _edge_ends(net)
    straight, beside = ("wa", "ab", "be", "ex"), ("wa", "ac", "cd", "db", "be", "ex")
    round_the_block, long = ("wa", "ab", "bd", "dc", "ca", "aw"), ("wa", "ac", "cf", "fg", "ge", "ex")
    assert _comes_back(ends, round_the_block) and not any(_comes_back(ends, route) for route in (straight, beside, long))
    routes = dict.fromkeys((straight, beside, round_the_block, long), 1)

    found = _direct_routes(net, ends, routes, {"ab"}, tmp_path, timeout_seconds=60)
    # From w to x 1,600 m is the fastest way; 1,800 m stays, 3,400 m does not. Round the block is 1.2 times a turn at a.
    assert set(found["routes"]) == {straight, beside}
    assert found["report"] == {"limit": DETOUR_LIMIT, "left_out_too_long": 1, "left_out_coming_back": 1,
                               "left_out_through_destination_only_roads": 0, "counted_edges_kept_with_a_detour": {}}

    # The roads fg and dc are counted and reached by these two routes only: each keeps its route and is named.
    found = _direct_routes(net, ends, routes, {"ab", "fg", "dc"}, tmp_path, timeout_seconds=60)
    assert set(found["routes"]) == set(routes)
    kept = found["report"]["counted_edges_kept_with_a_detour"]
    assert set(kept) == {"fg", "dc"} and kept["fg"] > 2


def test_a_road_for_destination_traffic_is_used_at_the_ends_of_a_route_but_not_in_between(tmp_path: Path) -> None:
    net = _block(tmp_path)
    text = net.read_text(encoding="utf-8")
    for edge, tags in (("cd", {"vehicle": "destination;permit"}), ("dc", {"access": "destination", "motor_vehicle": "yes"})):
        start = text.index("</edge>", text.index(f'<edge id="{edge}"'))
        text = text[:start] + "".join(f'<param key="{key}" value="{value}"/>' for key, value in tags.items()) + text[start:]
    net.write_text(text, encoding="utf-8")
    # The more specific tag of dc opens it again.
    assert _destination_roads(net) == {"cd"}
    straight, beside = ("wa", "ab", "be", "ex"), ("wa", "ac", "cd", "db", "be", "ex")
    to_it, from_it = ("wa", "ac", "cd"), ("cd", "db", "be", "ex")
    assert _passes_through(beside, {"cd"}) and not any(_passes_through(route, {"cd"}) for route in (straight, to_it, from_it, ("cd",)))
    routes = dict.fromkeys((straight, beside, to_it, from_it), 1)
    found = _direct_routes(net, _edge_ends(net), routes, {"ab"}, tmp_path, timeout_seconds=60)
    assert set(found["routes"]) == {straight, to_it, from_it} and found["report"]["left_out_through_destination_only_roads"] == 1


def test_a_trip_through_a_closed_road_is_led_round_it_and_measured_against_the_legal_way(tmp_path: Path) -> None:
    net = _block(tmp_path)
    text = net.read_text(encoding="utf-8")
    # The main road between a and b is closed to through traffic; the way over c and d is legal.
    start = text.index("</edge>", text.index('<edge id="ab"'))
    net.write_text(text[:start] + '<param key="motor_vehicle" value="destination"/>' + text[start:], encoding="utf-8")
    ways = _ways_between(net, [("wa", "ex"), ("wa", "ab")], _destination_roads(net), tmp_path, "legal", timeout_seconds=60)
    legal = ("wa", "ac", "cd", "db", "be", "ex")
    assert ways == {("wa", "ex"): legal, ("wa", "ab"): ("wa", "ab")}
    # 3,400 m is 1.9 times the legal 1,800 m: out. The legal way itself stays, whatever the closed shortcut would take.
    long = ("wa", "ac", "cf", "fg", "ge", "ex")
    found = _direct_routes(net, _edge_ends(net), dict.fromkeys((legal, long), 1), {"cd"}, tmp_path, timeout_seconds=60)
    assert set(found["routes"]) == {legal}
