"""Signals that OSM tags ``traffic_signals=emergency``: dark until an ambulance or fire engine leaves its station.

netconvert makes an ordinary signal of every ``highway=traffic_signals`` node, one that runs all day. Such a node gets no
light here: its tag is taken out of the filtered extract (ASTRA's own copy, never the source file), so that every later
step of the build sees a node without a signal. The light stays where the node belongs to a junction with other signals.
"""

from __future__ import annotations

from collections import Counter
from contextlib import nullcontext
import gzip
import json
from pathlib import Path
from typing import Any, Collection, Iterable, Mapping
import xml.etree.ElementTree as ET

from .artifact_io import atomic_writer

# Where the taken-out tag stays readable in the filtered extract.
_KEPT_TAG = "astra:highway"


def _open(path: Path) -> Any:
    return gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb")


def _tags(element: ET.Element) -> dict[str, str]:
    return {tag.get("k", ""): tag.get("v", "") for tag in element.findall("tag")}


def _values(tags: Mapping[str, str], key: str) -> set[str]:
    return {value.strip() for value in tags.get(key, "").split(";") if value.strip()}


def emergency_signal_nodes(osm_file: Path) -> list[dict[str, Any]]:
    """The signal nodes of an extract with ``emergency`` among the values of ``traffic_signals``. One that has another
    value beside it, or that is a signalled crossing as well, is an ordinary light too: its row says why it stays."""
    from .split_junctions import _elements

    rows = []
    with _open(Path(osm_file)) as stream:
        for element in _elements(stream):
            if element.tag != "node":
                continue
            tags = _tags(element)
            values = _values(tags, "traffic_signals")
            if tags.get("highway") != "traffic_signals" or "emergency" not in values:
                continue
            row = {"node": element.get("id", ""), "result": "", "reason": ""}
            if values != {"emergency"}:
                row.update(result="light kept", reason="another_value_beside_emergency")
            elif "traffic_signals" in _values(tags, "crossing") or tags.get("crossing:signals") == "yes":
                row.update(result="light kept", reason="also_a_signalled_crossing")
            rows.append(row)
    return rows


def signal_groups(work_dir: Path) -> list[set[str]]:
    """The signal nodes of each junction as the build groups them, read from what _vehicle_signal_groups wrote: the nodes
    netconvert's ``--tls.join`` puts under one controller on the vehicle roads, and the signals around each stop-line centre."""
    from .split_junctions import _elements

    controllers: dict[str, set[str]] = {}
    nodes = Path(work_dir) / "vehicle_reference.nod.xml"
    if not nodes.is_file():  # a build without vehicle roads groups nothing
        return []
    for element in _elements(nodes):
        if element.tag == "node" and element.get("tl"):
            controllers.setdefault(element.get("tl", ""), set()).add(element.get("id", ""))
    groups = list(controllers.values())
    centres = Path(work_dir) / "stop_line_centres.json"
    if centres.is_file():
        for row in json.loads(centres.read_text(encoding="utf-8"))["centres"]:
            groups.append({*row["inner_signal_nodes"], *row["signalised_member_nodes"],
                           *(node for approach in row["approaches"] for node in approach["signals"])})
    return groups


def keep_grouped_signals(rows: Iterable[dict[str, Any]], groups: Iterable[Collection[str]]) -> list[str]:
    """Keep the light of each node that is in one of ``groups`` with another signal; return the nodes that lose theirs.

    ``groups`` are the signals the build puts under one controller. Emergency signals alone together are no ordinary
    signal: a group of them loses its light as a whole.
    """
    rows = list(rows)
    dark = {row["node"] for row in rows if not row["result"]}
    ordinary: dict[str, set[str]] = {}
    for group in groups:
        for node in dark & set(group):
            ordinary.setdefault(node, set()).update(set(group) - dark)
    for row in rows:
        if not row["result"]:
            others = sorted(ordinary.get(row["node"], ()))
            row.update({"result": "light kept", "reason": "another_signal_at_the_junction", "other_signals": others}
                       if others else {"result": "no light", "reason": "emergency_signal_alone"})
    return sorted(row["node"] for row in rows if row["result"] == "no light")


def take_signals_out(osm_file: Path, nodes: Collection[str]) -> None:
    """Rename the ``highway`` tag of the given nodes in the filtered extract."""
    osm_file = Path(osm_file)
    with _open(osm_file) as stream:
        tree = ET.parse(stream)
    for node in tree.getroot().iter("node"):
        if node.get("id") in nodes:
            for tag in node.findall("tag"):
                if tag.get("k") == "highway":
                    tag.set("k", _KEPT_TAG)
    with atomic_writer(osm_file) as raw:
        with (gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) if osm_file.suffix == ".gz" else nullcontext(raw)) as handle:
            tree.write(handle, encoding="utf-8", xml_declaration=True)


def lights_in_the_net(rows: Iterable[dict[str, Any]], net_file: Path, joins: Iterable[Collection[str]]) -> None:
    """Correct the rows by the built net: a node without a signal of its own can lie in a junction that later steps give
    a light for other signals (a joined junction, or the centre of the stop lines around it)."""
    from .split_junctions import _elements, cluster_id

    junction_of = {node: cluster_id(nodes) for nodes in joins for node in nodes}
    dark = [row for row in rows if row["result"] == "no light"]
    if not dark:
        return
    types = {element.get("id"): element.get("type", "") for element in _elements(Path(net_file)) if element.tag == "junction"}
    for row in dark:
        junction = junction_of.get(row["node"], row["node"])
        if types.get(junction, "").startswith("traffic_light"):
            row.update(result="light kept", reason="light_of_other_signals_at_the_junction", junction=junction)


def summary(rows: Collection[Mapping[str, Any]]) -> dict[str, Any]:
    counts = Counter(row["result"] for row in rows)
    return {"status": "measured" if rows else "no_effect", "node_count": len(rows), "no_light_count": counts["no light"],
            "light_kept_count": counts["light kept"], "nodes": list(rows)}
