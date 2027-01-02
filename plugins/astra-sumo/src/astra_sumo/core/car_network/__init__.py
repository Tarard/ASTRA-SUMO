"""One road for a car is one edge, one place is one junction: clean a network for cars alone of its short pieces.

The layer for cars is cut from a master with foot paths, cycle paths and tracks. There a road is cut wherever somebody else
meets it: at a foot crossing, where a cycle lane starts, where a pavement changes sides, and wherever one tag of the map
changes. In the layer for cars nothing happens at most of these places, and the road stays in pieces of a few metres (Hamburg,
January 2027: 1,542 pieces under 10 m, against 403 in a plain import). A piece shorter than a car stores no car and breaks
every rule that looks from one junction to the next. netconvert merges such pieces (``--geometry.remove``) only when they agree
in everything, and they differ in what a car does not care about.

**Lanes by their role for a car.** A lane that no motor vehicle may use (pavement, cycle lane) is left out, with the crossings
and the links of walkers and cycles. Whether cycles may also use a car lane does not count.

**One road, one edge.** A node is passed when every road into it continues in exactly one road, lane by lane in the same order,
with the same speed and classes, and no light and no other road stands there. Everything else is kept: a lane that begins or
ends, a new speed, a bus lane, a lane-change line, a light, a junction. A piece shorter than ``CAR_M`` takes speed, lane-change
lines and classes from the road it leads into, because a car can neither stop nor change lanes on it. The pieces between two kept
nodes are one road with the street name, road class, lane widths and map tags of the longest piece.

**One place, one junction.** A piece shorter than ``CAR_M`` between two nodes is no road but part of the junction there: the
strip with the foot crossing behind a stop line, a lane that begins three metres before the stop line, the gap between the two
halves of a junction. Its two nodes become one. Between two lights the limit is ``GAP_M``: a stop line, the junction behind it
and the crossing after that are one place. A junction without a light counts as lit when every road into it passes a light just
before, or when every branch of a fork ends at one: on the map its lights stand at the stop lines only. Two roads from one node
that still lie on each other where the shorter one ends are one surface, and part of the junction too. Left apart are the ends of
the network, a roundabout, a railway crossing, groups wider than ``SPAN_M``, and a side street that enters without a light beside
a place that has one: a join never gives a road a light that the map does not show.

**The way of every lane stays.** For every lane that leads into a joined junction the lanes it reached through the short pieces
are worked out, with the classes that may go there, and written as the links of the new junction. Where a car could change lanes on
a short piece, the lanes beside each other count together: what such a group of lanes could reach, and which group of lanes of the
next road, it reaches still. A bus lane between two car lanes parts them into two groups. Lanes of one road that lead into one road
keep their order. After every step all links between two roads are compared with the network before. A place or a road where one is
missing or new stays as it was, and the others are cleaned without it.

The report names what was done; ``<output>.old-edges.json`` says where every old edge went, for whatever was bound to one: a position
on the old edge plus ``shift_m`` is the position on the new one.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .model import CAR_M, Net, Roads, cars_only
from .places import join_all_places
from .roads import merge_roads
from .surface import keep_roads_apart

__all__ = ["one_road_for_cars"]


# The third rule (surface) changes how roads are drawn, not how cars drive. It is off until its last places are settled.
KEEP_ROADS_APART = False


def one_road_for_cars(net_file: Path, output: Path, *, join_places: bool = True, keep_apart: bool | None = None,
                      timeout_seconds: float = 900.0) -> dict[str, Any]:
    """Write ``output``, the network for cars alone with one edge per road and one junction per place.

    Status ``measured``: written. ``no_effect``: nothing to clean. ``blocked``: a step failed or changed a link; ``file`` is then
    None and the network before stays the one to use. ``roads``, ``junctions`` and ``surface`` have the report of each rule.
    """
    net_file, output = Path(net_file).resolve(), Path(output).resolve()
    net = Net(net_file, output, timeout_seconds)
    before = {limit: Roads(net.root).short_count(limit) for limit in (CAR_M, 10.0)}
    removed = cars_only(net.root)
    roads = Roads(net.root)
    edges_before = len(roads.edges)
    net.start_places(roads)
    report: dict[str, Any] = {"roads": merge_roads(net)}
    if join_places and report["roads"]["status"] != "blocked":
        net, report["junctions"] = join_all_places(net)
    if (KEEP_ROADS_APART if keep_apart is None else keep_apart) and all(step["status"] != "blocked" for step in report.values()):
        report["surface"] = keep_roads_apart(net)
    for step in report.values():
        if step["status"] == "blocked":
            return {"status": "blocked", "reason": step["reason"], "file": None, **report}
    if all(step["status"] == "no_effect" for step in report.values()):
        return {"status": "no_effect", "file": None, **report}
    roads = Roads(net.root)
    net.tree.write(output, encoding="utf-8", xml_declaration=True)
    table = output.with_suffix(".old-edges.json")
    rows = net.old_edges(roads)
    table.write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    return {"status": "measured", "file": str(output), "old_edges_file": str(table), "edges_before": edges_before,
            "edges_after": len(roads.edges), "shorter_than_a_car_before": before[CAR_M], "shorter_than_a_car_after": roads.short_count(),
            "shorter_than_10_m_before": before[10.0], "shorter_than_10_m_after": roads.short_count(10.0), "removed": removed, **report}
