"""A slip road beside a light in the network for cars: room before the light where it leaves, and who gives way where it comes in."""

from __future__ import annotations

from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pytest

from astra_sumo.core.car_network.model import Net, Roads
from astra_sumo.core.car_network.places import _up_to_its_stop_line, only_parts
from astra_sumo.core.car_network.right_of_way import _ways, _yields_to, let_crossing_ways_yield
from astra_sumo.core.car_network.room import give_room
from test_car_network_ends import LIGHT, PLAIN, Edges, Nodes, _net, _open

pytestmark = pytest.mark.skipif(shutil.which("netconvert") is None, reason="netconvert is not installed")

# A road from w parts at p before its light at j. The slip road comes in at m, into the exit to o. Cars from n have the same light.
NODES: Nodes = {"w": (-300, 0, PLAIN), "p": (-36, 0, PLAIN), "j": (0, 0, LIGHT), "e": (300, 0, PLAIN), "n": (0, 300, PLAIN), "m": (0, -50, PLAIN),
                "o": (0, -300, PLAIN)}
EDGES: Edges = {"w_p": ("w", "p", 1), "p_j": ("p", "j", 1), "j_e": ("j", "e", 1), "n_j": ("n", "j", 1), "j_m": ("j", "m", 1), "m_o": ("m", "o", 1),
                "p_m": ("p", "m", 1)}
ROUND_THE_CORNER = {"p_m": "-36,0 -22,-4 -8,-20 0,-50"}


def _who_yields(net: Net) -> dict[str, set[str]]:
    """At m: each road with those it gives way to."""
    ways = {way.index: way.link[0] for way in _ways(net.root) if way.node == "m"}
    return {road: {ways[other] for other in _yields_to(net.root)["m"].get(index, ())} for index, road in ways.items()}


def test_a_place_where_a_road_only_parts_is_moved_back_as_far_as_cars_need(tmp_path: Path) -> None:
    """12 m before the light: more is missing than a side street could be moved."""
    nodes: Nodes = NODES | {"p": (-12, 0, PLAIN), "m": (-12, -200, PLAIN), "o": (-12, -300, PLAIN)}
    net = _open(_net(tmp_path, nodes, {**EDGES, "j_m": ("j", "o", 1)}))
    before = Roads(net.root)
    assert only_parts(before, "p") and not only_parts(before, "m") and not only_parts(before, "j")
    assert before.length("p_j") < 5
    report = give_room(net)
    roads = Roads(net.root)
    assert report["places_moved"] == 1 and roads.length("p_j") >= 15
    assert roads.links == before.links and roads.lit == before.lit


def test_up_to_the_stop_line_counts_from_where_the_road_parts(tmp_path: Path) -> None:
    """netconvert draws the two branches from where they no longer lie on each other, here 15 m behind the place."""
    root = ET.parse(_net(tmp_path, NODES, EDGES, shapes=ROUND_THE_CORNER)).getroot()
    lane = next(edge for edge in root.iter("edge") if edge.get("id") == "p_j").find("lane")
    lane.set("shape", "-21.00,0.00 -6.00,0.00")

    class Map:
        def own_stop_line(self, _roads: Roads, name: str, *_more: float, line: object) -> float | None:
            return -6.0 if name == "p_j" else None

    assert _up_to_its_stop_line(Roads(root), Map(), {}) == {"p_j": pytest.approx(30, abs=0.5)}


@pytest.mark.parametrize("lanes", [1, 2])
def test_a_slip_road_gives_way_at_its_end(tmp_path: Path, lanes: int) -> None:
    """It runs straight into the road behind, and the exit bends into it: netconvert lets it go first. With a lane more there each has its own."""
    net = _open(_net(tmp_path, NODES | {"m": (30, -50, PLAIN), "o": (330, -60, PLAIN)}, {**EDGES, "m_o": ("m", "o", lanes)},
                     [("j_m", 0, "m_o", lanes - 1), ("p_m", 0, "m_o", 0)], {"p_m": "-36,0 -30,-30 -10,-48 30,-50"}))
    before = Roads(net.root)
    assert _who_yields(net) == ({"j_m": {"p_m"}, "p_m": set()} if lanes == 1 else {"j_m": set(), "p_m": set()})
    report = let_crossing_ways_yield(net)
    after = Roads(net.root)
    assert report["slip_roads_that_give_way"] == (["p_m"] if lanes == 1 else [])
    assert _who_yields(net) == ({"j_m": set(), "p_m": {"j_m"}} if lanes == 1 else {"j_m": set(), "p_m": set()})
    assert after.links == before.links and after.lit == before.lit


def test_a_road_that_comes_from_elsewhere_keeps_its_right_of_way(tmp_path: Path) -> None:
    """Beside the light another street comes in, and no slip road."""
    nodes: Nodes = NODES | {"m": (30, -50, PLAIN), "o": (330, -60, PLAIN), "x": (-300, -50, PLAIN)}
    edges = {name: row for name, row in EDGES.items() if name != "p_m"} | {"x_m": ("x", "m", 1)}
    net = _open(_net(tmp_path, nodes, edges, [("j_m", 0, "m_o", 0), ("x_m", 0, "m_o", 0)]))
    before = _who_yields(net)
    report = let_crossing_ways_yield(net)
    assert report["slip_roads_that_give_way"] == [] and _who_yields(net) == before
