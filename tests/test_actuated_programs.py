"""Settings of actuated programs: loops that count, and cycles that stay within a limit."""
from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

from astra_sumo.core.tls.actuated import limit_cycles, set_jam_threshold


def _program(name: str, greens: list[int], *, kind: str = "actuated", top: int = 50, order: bool = False) -> str:
    rows = "".join(f'<phase duration="{green}" minDur="5" maxDur="{top}" state="G"{" next=" + chr(34) + "2" + chr(34) if order else ""}/>'
                   '<phase duration="3" state="y"/><phase duration="1" state="r"/>' for green in greens)
    return f'<tlLogic id="{name}" type="{kind}" programID="0" offset="0">{rows}</tlLogic>'


def _maxima(net: Path, name: str) -> list[float]:
    logic = next(row for row in ET.parse(net).getroot().iter("tlLogic") if row.get("id") == name)
    return [float(phase.get("maxDur")) for phase in logic.iter("phase") if phase.get("maxDur")]


def test_no_cycle_is_longer_than_the_limit_and_the_greens_keep_their_proportion(tmp_path: Path) -> None:
    net = tmp_path / "n.net.xml"
    # Theodor-Heuss-Platz, Hamburg: a left-turn green planned for 6 s ran for up to 50 s and the others waited.
    net.write_text("<net>" + _program("three and a left", [23, 6, 23, 23]) + _program("two", [41, 41]) + _program("one", [82])
                   + _program("six", [13, 6, 13, 6, 13, 13]) + _program("own order", [23, 23, 23], order=True)
                   + _program("fixed", [31, 31, 31], kind="static") + "</net>", encoding="utf-8")

    assert limit_cycles(net) == 2
    assert _maxima(net, "three and a left") == [31.0, 8.0, 31.0, 31.0]
    assert sum(_maxima(net, "six")) + 6 * 4 <= 120
    # Two greens of 50 s stay below the limit, one green has no cycle to limit.
    assert (_maxima(net, "two"), _maxima(net, "one")) == ([50.0, 50.0], [50.0])
    assert _maxima(net, "own order") == [50.0] * 3 and _maxima(net, "fixed") == [50.0] * 3
    assert limit_cycles(net) == 0


def test_a_program_gets_one_jam_threshold_and_keeps_its_own(tmp_path: Path) -> None:
    net = tmp_path / "n.net.xml"
    own = _program("own", [23, 23]).replace("</tlLogic>", '<param key="jam-threshold" value="10"/></tlLogic>')
    net.write_text("<net>" + _program("bare", [23, 23]) + own + _program("fixed", [31], kind="static") + "</net>", encoding="utf-8")

    assert (set_jam_threshold(net), set_jam_threshold(net)) == (1, 0)
    values = {row.get("id"): [param.get("value") for param in row.iter("param")] for row in ET.parse(net).getroot().iter("tlLogic")}
    assert values == {"bare": ["30"], "own": ["10"], "fixed": []}
