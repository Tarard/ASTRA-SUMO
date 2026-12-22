"""Which drawn routes count as turning back."""

from __future__ import annotations

import subprocess
from pathlib import Path

from astra_sumo.core.command_runner import resolve_sumo_program
from astra_sumo.core.twin_calibrators import _edge_ends, _turns_back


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
