"""Settings of actuated programs: loops that count."""
from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

from astra_sumo.core.tls.actuated import set_jam_threshold


def _program(name: str, greens: list[int], *, kind: str = "actuated") -> str:
    rows = "".join(f'<phase duration="{green}" minDur="5" maxDur="50" state="G"/>'
                   '<phase duration="3" state="y"/><phase duration="1" state="r"/>' for green in greens)
    return f'<tlLogic id="{name}" type="{kind}" programID="0" offset="0">{rows}</tlLogic>'


def test_a_program_gets_one_jam_threshold_and_keeps_its_own(tmp_path: Path) -> None:
    net = tmp_path / "n.net.xml"
    own = _program("own", [23, 23]).replace("</tlLogic>", '<param key="jam-threshold" value="10"/></tlLogic>')
    net.write_text("<net>" + _program("bare", [23, 23]) + own + _program("fixed", [31], kind="static") + "</net>", encoding="utf-8")

    assert (set_jam_threshold(net), set_jam_threshold(net)) == (1, 0)
    values = {row.get("id"): [param.get("value") for param in row.iter("param")] for row in ET.parse(net).getroot().iter("tlLogic")}
    assert values == {"bare": ["30"], "own": ["10"], "fixed": []}
