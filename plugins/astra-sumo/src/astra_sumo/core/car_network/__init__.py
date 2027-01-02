"""The network for cars alone: one edge for a road, one junction for a place, room to queue before a light, lanes that lead where the map says.

The layer for cars is cut from a master with foot paths, cycle paths and tracks. There a road is cut wherever somebody else
meets it: at a foot crossing, where a cycle lane starts, where a pavement changes sides, and wherever one tag of the map
changes. In the layer for cars nothing happens at most of these places, and the road stays in pieces of a few metres (Hamburg,
January 2027: 1,542 pieces under 10 m, against 403 in a plain import). A piece shorter than a car stores no car and breaks
every rule that looks from one junction to the next. Junctions are in parts for the same reason, and their stop lines stand where
netconvert happens to cut the roads.

Each step mends one kind of fault, place by place. A place where the check of the step fails stays as it was and is named in its report;
a step that fails as a whole leaves the network as it was before it. In this order:

1. ``model.cars_only`` **Lanes by their role for a car.** A lane that no motor vehicle may use (pavement, cycle lane) is left out, with
   the crossings and the links of walkers and cycles. Whether cycles may also use a car lane does not count. A one-way road then lies
   in the middle of its line on the map (``drawing.on_their_line``).
2. ``pockets`` **Lanes begin in time.** A turning lane that begins just before a light begins 35 m before it; behind a junction a road is
   at once like the road that follows.
3. ``roads`` **One road, one edge.** A node is passed when every road into it continues in exactly one road, lane by lane, with the same
   speed and classes, and no light and no other road stands there. A lane that begins or ends, a new speed, a bus lane, a lane-change
   line, a light, a bridge and a junction stay.
4. ``ends`` **A road ends where its line on the map ends**, not where netconvert would cut it to draw a junction.
5. ``places`` **One place, one junction.** A piece shorter than a car between two nodes is no road but part of the junction there, and so is
   the gap between two lights of one junction (``map_lights`` tells which). A road on which two cars have room up to its stop line on the map
   stays one, however little of it netconvert has drawn. A join moves no stop line, and a road without a light on the map gets none; a light
   that the map has for one direction does not stop the other (``named_lights``). Whether a way that passes the place twice is a turn into
   another street, a turning round or a way round a restriction says the map. Left apart are the ends of the network, a roundabout, a
   railway crossing and groups wider than 75 m.
6. ``surface`` **Two roads never lie on the same ground.** Once more after the stop lines: later steps move roads, too.
7. ``room`` **Two cars have room in front of every light**, and where cars come into the network.
8. ``turns`` **Every lane leads where the map says** (``street_map``): turn restrictions, painted arrows, no turning back at a light.
9. ``exits`` **An exit begins with as many lanes as one approach leads into it**: nobody merges inside a junction. Where the added lanes end
   the road is cut, and the cars let each other in there. An old edge on such a road can lie on both parts (``also`` in the table below).
10. ``drivable`` **Every way can be driven** by a lane, without a lane change on a road that is too short for it.
11. ``drawing`` **An exit begins where its lane ends**, and a place where a road only runs on takes no ground.
12. ``stop_lines`` **The stop line stands where the map has it**, and a road goes on to the first path that crosses its way.
13. ``right_of_way`` **Two ways that cross know each other**: one of them yields, and they never have green together as if they did not meet.
   Ways that need not meet are drawn apart, also where one yields.
14. ``waiting`` **Who waits stands in nobody's way**: at the stop line (before the step above, and once more for those that it told to yield), and
   inside a junction.

**The way of every lane stays** through all steps but ``turns`` and ``drivable``. For every lane that leads into a joined junction the
lanes it reached through the short pieces are worked out, with the classes that may go there, and written as the links of the new
junction. Where a car could change lanes on a short piece, the lanes beside each other count together: what such a group of lanes could
reach, and which group of lanes of the next road, it reaches still. A bus lane between two car lanes parts them into two groups. Lanes of
one road that lead into one road keep their order. After every step all links between two roads are compared with the network before.
Only ``turns`` closes ways, those the map does not have (``turns.ways_closed`` names them), and ``drivable`` opens lanes, never roads.

The report names what was done; ``<output>.old-edges.json`` says where every old edge went, for whatever was bound to one: a position
on the old edge plus ``shift_m`` is the position on the new one. Of an edge that lies in a junction now it says which road stops there.
"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from typing import Any

import shapely

from .drawing import draw_anew, draw_the_ways, on_their_line
from .drivable import make_drivable
from .ends import draw_to_the_ends
from .exits import widen_exits
from .model import CAR_M, Net, Roads, cars_only
from .named_lights import leave_the_other_direction_free, stop_at_the_own_light
from .places import join_all_places
from .pockets import settle_lanes
from .right_of_way import let_crossing_ways_yield
from .roads import merge_roads
from .room import give_room
from .stop_lines import draw_stop_lines
from .surface import keep_roads_apart
from .turns import apply_the_maps_turns
from .waiting import clear_the_stop_lines, clear_the_waiting_places

__all__ = ["one_road_for_cars"]


# What a step may run into on a map or a network that nobody foresaw. It is then left out and named, as when netconvert fails.
_FAILURES = (ArithmeticError, AttributeError, LookupError, OSError, EOFError, RuntimeError, StopIteration, TypeError, ValueError, ET.ParseError,
             shapely.errors.ShapelyError)


def one_road_for_cars(net_file: Path, output: Path, *, osm_file: Path | None = None, join_places: bool = True,
                      keep_apart: bool = True, timeout_seconds: float = 900.0) -> dict[str, Any]:
    """Write ``output``, the network for cars alone with one edge per road and one junction per place.

    Status ``measured``: written. ``no_effect``: nothing to clean. ``blocked``: no step could be used; ``file`` is then None and the
    network before stays the one to use. Every step has its own report under its name. A step that failed or would have changed a way
    of the cars is named in ``steps_blocked``; the network goes on as it was before that step. Without ``osm_file`` the rules that ask
    the map are left out.
    """
    try:
        return _clean(Path(net_file).resolve(), Path(output).resolve(), Path(osm_file).resolve() if osm_file else None, join_places, keep_apart,
                      timeout_seconds)
    except _FAILURES as error:  # a net file that is not what netconvert writes
        return {"status": "blocked", "reason": "the_network_could_not_be_read", "error": repr(error)[:400], "file": None, "steps_blocked": []}


def _clean(net_file: Path, output: Path, street_map: Path | None, join_places: bool, keep_apart: bool, timeout_seconds: float) -> dict[str, Any]:
    net = Net(net_file, output, timeout_seconds)
    before = {limit: Roads(net.root).short_count(limit) for limit in (CAR_M, 10.0)}
    removed = cars_only(net.root)
    roads = Roads(net.root)
    edges_before = len(roads.edges)
    net.start_places(roads)
    removed["one_way_roads_laid_on_their_line"] = on_their_line(net.root)
    if (drawn := net.convert() if removed["one_way_roads_laid_on_their_line"] else None) is not None:
        net.take(drawn)  # the steps measure from the lanes as they are drawn
    report: dict[str, dict[str, Any]] = {}

    def run(name: str, step: Callable[..., Any], *more: Any) -> None:
        nonlocal net
        now = net.copy()
        try:
            result = step(now, *more)
        except _FAILURES as error:
            report[name] = {"status": "blocked", "reason": "the_step_failed", "error": repr(error)[:400]}
            return
        now, report[name] = result if isinstance(result, tuple) else (now, result)
        if report[name]["status"] == "measured":
            net = now

    run("lanes", settle_lanes, street_map)
    run("roads", merge_roads)
    run("ends", draw_to_the_ends)
    if join_places:
        run("junctions", join_all_places, street_map)
    if street_map:
        run("named_lights", leave_the_other_direction_free, street_map)
        run("own_lights", stop_at_the_own_light, street_map)
    if keep_apart:
        run("surface", keep_roads_apart)
    run("room", give_room)
    if street_map:
        run("turns", apply_the_maps_turns, street_map)
    run("exits", widen_exits, street_map)
    run("drivable", make_drivable, street_map)
    run("drawing", draw_anew)
    if street_map:
        run("stop_lines", draw_stop_lines, street_map)
        if report["stop_lines"]["status"] == "measured":
            run("room_behind_stop_lines", give_room)  # a stop line that moved back needs its room again
    if keep_apart:
        run("roads_apart_again", keep_roads_apart)  # the last step that moves roads: what the steps since ``surface`` brought back
    run("clear_stop_lines", clear_the_stop_lines)
    run("ways", draw_the_ways)
    run("right_of_way", let_crossing_ways_yield)
    run("clear_stop_lines_again", clear_the_stop_lines)  # of those that have to yield only since the step before
    if report["clear_stop_lines_again"]["status"] == "measured":
        run("ways_again", draw_the_ways)
        run("right_of_way_again", let_crossing_ways_yield)
    run("waiting_places", clear_the_waiting_places)
    blocked = [name for name, step in report.items() if step["status"] == "blocked"]
    if not any(removed.values()) and not any(step["status"] == "measured" for step in report.values()):
        status = {"status": "blocked", "reason": report[blocked[0]]["reason"]} if blocked else {"status": "no_effect"}
        return {**status, "file": None, "steps_blocked": blocked, **report}
    roads = Roads(net.root)
    net.tree.write(output, encoding="utf-8", xml_declaration=True)
    table = output.with_suffix(".old-edges.json")
    table.write_text(json.dumps(net.old_edges(roads), indent=1) + "\n", encoding="utf-8")
    return {"status": "measured", "file": str(output), "old_edges_file": str(table), "steps_blocked": blocked, "edges_before": edges_before,
            "edges_after": len(roads.edges), "shorter_than_a_car_before": before[CAR_M], "shorter_than_a_car_after": roads.short_count(),
            "shorter_than_10_m_before": before[10.0], "shorter_than_10_m_after": roads.short_count(10.0), "removed": removed, **report}
