"""Read, write, and cut MATSim network_v2 files without changing any value.

A MATSim network is read as ordered ``<node>`` and ``<link>`` blocks plus the
verbatim text between them.  A region extract copies the selected blocks and
all surrounding text byte for byte, so the extract is itself a valid MATSim
network and its values are the source values.
"""

from __future__ import annotations

import collections
import gzip
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, Literal
from xml.sax.saxutils import escape

NODE_START = "\t\t<node "
LINK_START = "\t\t<link "
RegionRule = Literal["touch", "inside"]

_ATTR = re.compile(r'([\w:.-]+)="([^"]*)"')
_CRS = re.compile(r'<attribute name="coordinateReferenceSystem" class="[^"]*">([^<]*)</attribute>')


class MatsimImportBlocked(ValueError):
    """The input holds something the lossless import cannot carry; ``code`` names it."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def open_text(path: Path, mode: str = "r"):
    if str(path).endswith(".gz"):
        return gzip.open(path, mode + "t", encoding="utf-8", newline="")
    return open(path, mode, encoding="utf-8", newline="")


def read_blocks(path: Path) -> Iterator[tuple[str, str]]:
    """Yield ("text", line), ("node", block) or ("link", block) in file order, lines with their newlines."""
    with open_text(path) as handle:
        block: list[str] = []
        kind: str | None = None
        close = ""
        for line in handle:
            if kind is not None:
                block.append(line)
                if line.rstrip("\r\n") == close:
                    yield kind, "".join(block)
                    block, kind = [], None
                continue
            for name, start in (("node", NODE_START), ("link", LINK_START)):
                if line.startswith(start):
                    if line.rstrip("\r\n").endswith("/>"):
                        yield name, line
                    else:
                        block, kind, close = [line], name, f"\t\t</{name}>"
                    break
            else:
                yield "text", line
        if kind is not None:
            raise MatsimImportBlocked("unterminated_block", f"unterminated <{kind}> block at end of {path}")


def head_attrs(block: str) -> dict[str, str]:
    """XML attributes of the first line of a block, unescaped."""
    first = block.split("\n", 1)[0]
    return {k: (ET.fromstring(f'<a v="{v}"/>').get("v") if "&" in v else v) for k, v in _ATTR.findall(first)}


def parse_block(block: str) -> tuple[dict[str, str], list[tuple[str, str, str]]]:
    element = ET.fromstring(block)
    attrs = [(a.get("name"), a.get("class"), a.text or "") for a in element.findall("attributes/attribute")]
    extra = [child.tag for child in element if child.tag != "attributes"]
    if extra:
        raise MatsimImportBlocked(
            "unsupported_child_element", f"unsupported child elements {extra} in {element.tag} {element.get('id')}"
        )
    return dict(element.attrib), attrs


def read_network(path: Path) -> tuple[list[str], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Parse a MATSim network into the verbatim text segments and ordered nodes and links."""
    skeleton: list[str] = []
    nodes: dict[str, dict[str, Any]] = {}
    links: dict[str, dict[str, Any]] = {}
    segment: list[str] = []
    position = 0
    for kind, payload in read_blocks(path):
        if kind == "text":
            segment.append(payload)
            continue
        if segment or not skeleton:
            skeleton.append("".join(segment))
            segment = []
            position = len(skeleton) - 1
        attrib, attrs = parse_block(payload)
        target = nodes if kind == "node" else links
        if attrib["id"] in target:
            raise MatsimImportBlocked("duplicate_id", f"duplicate {kind} id {attrib['id']}")
        target[attrib["id"]] = {"xml": attrib, "attrs": attrs, "seg": position}
    skeleton.append("".join(segment))
    return skeleton, nodes, links


def network_crs(skeleton: Iterable[str]) -> str | None:
    crs = None
    for segment in skeleton:
        match = _CRS.search(segment)
        if match:
            crs = match.group(1)
    return crs


def link_modes(xml: dict[str, str]) -> set[str]:
    """MATSim modes of a link; network_v2.dtd defaults a missing modes attribute to "car"."""
    return set(filter(None, xml.get("modes", "car").split(",")))


def _attr_escape(value: str) -> str:
    return escape(value, {'"': "&quot;"})


def write_block(
    kind: str,
    xml_order: list[str],
    xml_values: dict[str, str],
    attrs: dict[str, str],
    classes: dict[str, str],
    sort_attrs: bool,
) -> str:
    """Write one block in the MATSim NetworkWriter v2 layout."""
    keys = [k for k in xml_order if k in xml_values] + [k for k in xml_values if k not in xml_order]
    head = " ".join(f'{k}="{_attr_escape(xml_values[k])}"' for k in keys)
    lines = [f"\t\t<{kind} {head} >\n"]
    if attrs:
        items = sorted(attrs.items()) if sort_attrs else list(attrs.items())
        lines.append("\t\t\t<attributes>\n")
        for name, value in items:
            lines.append(
                f'\t\t\t\t<attribute name="{_attr_escape(name)}" class="{_attr_escape(classes[name])}">'
                f"{escape(value)}</attribute>\n"
            )
        lines.append("\t\t\t</attributes>\n")
    lines.append(f"\t\t</{kind}>\n")
    return "".join(lines)


def canonical_values(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Order-free node and link values, for a value-by-value comparison."""
    _, nodes, links = read_network(path)
    return (
        {k: (v["xml"], sorted(v["attrs"])) for k, v in nodes.items()},
        {k: (v["xml"], sorted(v["attrs"])) for k, v in links.items()},
    )


def parse_mode_list(value: str | Iterable[str] | None) -> set[str]:
    if value is None:
        return set()
    items = value.split(",") if isinstance(value, str) else list(value)
    return {item.strip() for item in items if item and item.strip()}


def _load_boundary(path: Path, boundary_crs: str, crs: str):
    import shapely
    import shapely.geometry
    import shapely.ops
    from pyproj import Transformer

    data = json.loads(path.read_text(encoding="utf-8"))
    features = data["features"] if data.get("type") == "FeatureCollection" else [data]
    geometry = shapely.geometry.shape(features[0]["geometry"] if "geometry" in features[0] else features[0])
    if boundary_crs != crs:
        transformer = Transformer.from_crs(boundary_crs, crs, always_xy=True)
        geometry = shapely.ops.transform(transformer.transform, geometry)
    shapely.prepare(geometry)
    return geometry


def extract_matsim_region(
    *,
    network_file: Path,
    output_file: Path,
    boundary_file: Path | None = None,
    boundary_crs: str = "EPSG:4326",
    rule: RegionRule = "touch",
    exclude_modes: Iterable[str] = (),
    crs_override: str | None = None,
) -> dict[str, Any]:
    """Copy the selected node and link blocks of a MATSim network verbatim.

    ``touch`` keeps a link when a node is inside the boundary or its straight
    segment crosses it; ``inside`` keeps a link only when both nodes are inside.
    A link is dropped by ``exclude_modes`` only when every one of its modes is
    listed; a mixed link is kept whole.  Kept nodes are the end nodes of kept
    links.  Without a boundary every node counts as inside.
    """
    import numpy as np
    import shapely

    if rule not in ("touch", "inside"):
        raise ValueError("rule must be touch or inside")
    source = Path(network_file)
    out = Path(output_file)
    if out.resolve() == source.resolve() or (boundary_file and out.resolve() == Path(boundary_file).resolve()):
        raise ValueError("refusing to overwrite an input")
    crs = None
    ids: list[str] = []
    xs: list[float] = []
    ys: list[float] = []
    links: list[tuple[str, str, str, str]] = []
    for kind, payload in read_blocks(source):
        if kind == "node":
            head = head_attrs(payload)
            ids.append(head["id"])
            xs.append(float(head["x"]))
            ys.append(float(head["y"]))
        elif kind == "link":
            head = head_attrs(payload)
            links.append((head["id"], head["from"], head["to"], head.get("modes", "car")))
        elif crs is None and 'name="coordinateReferenceSystem"' in payload:
            crs = ET.fromstring(payload.strip()).text
    source_link_count = len(links)
    excluded = parse_mode_list(exclude_modes)
    if excluded:
        links = [link for link in links if not set(filter(None, link[3].split(","))) <= excluded]
    if crs_override:
        crs = crs_override

    if boundary_file is not None:
        if not crs:
            raise MatsimImportBlocked(
                "network_crs_missing", "network has no coordinateReferenceSystem attribute; pass network_crs"
            )
        geometry = _load_boundary(Path(boundary_file), boundary_crs, crs)
        inside = shapely.contains_xy(geometry, np.array(xs), np.array(ys)).tolist()
    else:
        geometry = None
        inside = [True] * len(ids)
    is_in = dict(zip(ids, inside))
    position = {n: (x, y) for n, x, y in zip(ids, xs, ys)}
    unknown_nodes = sorted({n for _, f, t, _ in links for n in (f, t) if n not in is_in})
    if unknown_nodes:
        raise MatsimImportBlocked("link_node_missing", f"links reference undefined nodes, e.g. {unknown_nodes[:5]}")

    passing: set[str] = set()
    if rule == "touch" and geometry is not None:
        x0, y0, x1, y1 = geometry.bounds
        candidates = [
            lid for lid, f, t, _ in links
            if not is_in[f] and not is_in[t]
            and max(position[f][0], position[t][0]) >= x0 and min(position[f][0], position[t][0]) <= x1
            and max(position[f][1], position[t][1]) >= y0 and min(position[f][1], position[t][1]) <= y1
        ]
        if candidates:
            ends = {lid: (f, t) for lid, f, t, _ in links}
            segments = shapely.linestrings([[position[ends[c][0]], position[ends[c][1]]] for c in candidates])
            passing = {c for c, hit in zip(candidates, shapely.intersects(geometry, segments)) if hit}

    keep_links: set[str] = set()
    keep_nodes: set[str] = set()
    crossing: collections.Counter[str] = collections.Counter()
    for lid, f, t, modes in links:
        f_in, t_in = is_in[f], is_in[t]
        if (f_in and t_in) if rule == "inside" else (f_in or t_in or lid in passing):
            keep_links.add(lid)
            keep_nodes.update((f, t))
            group = "pt" if modes == "pt" else "other"
            if f_in != t_in:
                crossing[f"{group}:one_node_inside"] += 1
            elif not f_in:
                crossing[f"{group}:passing_through"] += 1

    out.parent.mkdir(parents=True, exist_ok=True)
    node_count = link_count = 0
    with open_text(out, "w") as handle:
        for kind, payload in read_blocks(source):
            if kind == "text":
                handle.write(payload)
            elif kind == "node":
                if head_attrs(payload)["id"] in keep_nodes:
                    handle.write(payload)
                    node_count += 1
            elif head_attrs(payload)["id"] in keep_links:
                handle.write(payload)
                link_count += 1
    return {
        "source": str(source),
        "source_sha256": sha256_file(source),
        "boundary": str(boundary_file) if boundary_file else None,
        "boundary_sha256": sha256_file(Path(boundary_file)) if boundary_file else None,
        "boundary_crs": boundary_crs if boundary_file else None,
        "network_crs": crs,
        "rule": rule,
        "exclude_modes": sorted(excluded),
        "source_nodes": len(ids),
        "source_links": source_link_count,
        "source_links_dropped_by_mode": source_link_count - len(links),
        "nodes_inside_boundary": sum(inside),
        "extract_nodes": node_count,
        "extract_links": link_count,
        "extract_nodes_outside_boundary": node_count - sum(1 for n in keep_nodes if is_in[n]),
        "boundary_crossing_links": dict(crossing),
        "extract": str(out),
        "extract_sha256": sha256_file(out),
    }
