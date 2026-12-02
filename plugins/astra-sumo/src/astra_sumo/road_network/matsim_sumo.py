"""Lossless MATSim network_v2 to SUMO import with a roundtrip proof.

Every MATSim value is stored verbatim as a ``matsim:*`` param; values SUMO has
no place for go in a JSON sidecar.  SUMO's native fields (position, length,
speed, lanes, allow, name, type, junction type) are derived from those values.
The roundtrip rebuilds the MATSim file from the SUMO net and the sidecar and
compares it byte by byte and value by value with the source, then compares the
SUMO connections with the MATSim transitions that share a mode.

netconvert generates signal timing, priorities, lane-level connections, and
junction shapes; these are not MATSim facts.  MATSim capacity and flow values
are kept but SUMO does not use them.
"""

from __future__ import annotations

import collections
import json
import os
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

from ..core.command_runner import run_command
from .matsim_network import (
    MatsimImportBlocked,
    RegionRule,
    canonical_values,
    extract_matsim_region,
    link_modes,
    network_crs,
    open_text,
    parse_mode_list,
    read_network,
    sha256_file,
    write_block,
)

SIDECAR_FORMAT = "astra matsim->sumo meta v1"
REPORT_SCHEMA = "astra.matsim-import-report/v1"

# MATSim mode -> SUMO vehicle classes; a mode map file overrides single entries.
DEFAULT_MODE_MAP: dict[str, list[str]] = {
    "car": ["passenger"],
    "ride": ["passenger"],
    "taxi": ["taxi"],
    "truck": ["truck"],
    "truck8t": ["truck"],
    "truck18t": ["truck"],
    "truck40t": ["trailer"],
    "freight": ["truck"],
    "bike": ["bicycle"],
    "walk": ["pedestrian"],
    "motorcycle": ["motorcycle"],
    "bus": ["bus"],
    "tram": ["tram"],
    "rail": ["rail"],
    "train": ["rail"],
    # A MATSim pt link does not say which vehicle uses it, so any public-transport class may.
    "pt": ["bus", "coach", "tram", "rail_urban", "rail", "rail_electric", "rail_fast", "subway"],
}

# MATSim node "type" values netconvert accepts as given; others stay in a param only.
NATIVE_JUNCTION_TYPES = {
    "priority", "right_before_left", "left_before_right", "traffic_light", "traffic_light_right_on_red",
    "traffic_light_unregulated", "allway_stop", "priority_stop", "zipper", "unregulated",
}

NODE_NATIVE = {"id"}
LINK_NATIVE = {"id", "from", "to"}
MIN_LENGTH = 0.1  # SUMO POSITION_EPS; netconvert ignores a loaded length of 0
LOOP_SIZE = 10.0  # side of the drawn square for a self-loop link, metres
INVALID_ID_CHARS = set(" \t\n\r|\\'\";,<>&")
PRECISION = 6

# Native-field differences that mean SUMO does not carry a MATSim value as given.
BLOCKING_NATIVE_PROBLEMS = (
    "lane_count_diff",
    "lane_allow_diff",
    "edge_name_diff",
    "edge_type_diff",
    "lane_marked_acceleration_by_netconvert",
)

CLAIM_BOUNDARY = (
    "A measured import keeps every MATSim value: the MATSim file rebuilt from the SUMO net and the sidecar equals "
    "the source value by value, and the SUMO connections equal the MATSim transitions that share a mode. "
    "Signal timing, road priorities, lane-level connections and junction shapes come from netconvert, not MATSim. "
    "SUMO does not use MATSim capacity or flow values. Keep the sidecar with the net."
)


def _fmt(value: float) -> str:
    return repr(float(value))


def _param_lines(params: list[tuple[str, str]], indent: str) -> str:
    return "".join(f"{indent}<param key={quoteattr(k)} value={quoteattr(v)}/>\n" for k, v in params)


def _sumo_homes() -> list[Path]:
    """The pip package "eclipse-sumo" of this Python first, then SUMO_HOME."""
    homes = []
    try:
        import sumo  # noqa: F401

        homes.append(Path(sys.modules["sumo"].__file__).parent)
    except ImportError:
        pass
    if os.environ.get("SUMO_HOME"):
        homes.append(Path(os.environ["SUMO_HOME"]))
    return homes


def find_netconvert() -> str | None:
    exe = "netconvert.exe" if os.name == "nt" else "netconvert"
    for home in _sumo_homes():
        if (home / "bin" / exe).is_file():
            return str(home / "bin" / exe)
    return shutil.which("netconvert")


def _find_typemap() -> Path | None:
    candidates = [home / "data" / "typemap" / "osmNetconvert.typ.xml" for home in _sumo_homes()]
    return next((c for c in candidates if c.is_file()), None)


def load_mode_map(mode_map_file: Path | None) -> dict[str, list[str]]:
    mode_map = dict(DEFAULT_MODE_MAP)
    if mode_map_file is None:
        return mode_map
    override = json.loads(Path(mode_map_file).read_text(encoding="utf-8"))
    if not isinstance(override, dict) or not all(
        isinstance(k, str) and isinstance(v, list) and all(isinstance(c, str) for c in v) for k, v in override.items()
    ):
        raise ValueError("mode map must be a JSON object {matsim_mode: [sumo vClass, ...]}")
    mode_map.update(override)
    return mode_map


def _class_map(elements: dict[str, dict[str, Any]], kind: str) -> dict[str, str]:
    classes: dict[str, str] = {}
    for element in elements.values():
        for name, cls, _ in element["attrs"]:
            if classes.setdefault(name, cls) != cls:
                raise MatsimImportBlocked(
                    "attribute_class_conflict", f"{kind} attribute {name!r} has classes {classes[name]!r} and {cls!r}"
                )
    return classes


def _common_order(elements: dict[str, dict[str, Any]]) -> list[str]:
    orders = collections.Counter(tuple(e["xml"]) for e in elements.values())
    return list(orders.most_common(1)[0][0]) if orders else []


def check_lossless_guards(nodes: dict[str, dict[str, Any]], links: dict[str, dict[str, Any]]) -> None:
    """Stop on what SUMO cannot carry exactly instead of losing it silently."""
    bad = [i for i in [*nodes, *links] if not i or i[0] == ":" or INVALID_ID_CHARS & set(i)]
    if bad:
        raise MatsimImportBlocked("invalid_sumo_id", f"{len(bad)} ids are not valid SUMO ids, e.g. {bad[:5]}")
    elements = [*nodes.values(), *links.values()]
    if any(c in v for e in elements for v in [*e["xml"].values(), *(t for _, _, t in e["attrs"])] for c in "\t\n\r"):
        raise MatsimImportBlocked(
            "value_with_tab_or_line_break", "a value contains a tab or line break; netconvert drops these from params"
        )
    if any(name == "disallowedNextLinks" for link in links.values() for name, _, _ in link["attrs"]):
        raise MatsimImportBlocked(
            "turn_restrictions_present", "links carry disallowedNextLinks; this importer does not apply them yet"
        )
    with_z = sum("z" in n["xml"] for n in nodes.values())
    if 0 < with_z < len(nodes):
        raise MatsimImportBlocked(
            "partial_z", f"{with_z} of {len(nodes)} nodes have z; SUMO would read the others as z=0"
        )
    missing_nodes = sorted({n for link in links.values() for n in (link["xml"]["from"], link["xml"]["to"])} - set(nodes))
    if missing_nodes:
        raise MatsimImportBlocked("link_node_missing", f"links reference undefined nodes, e.g. {missing_nodes[:5]}")


def write_sumo_plain_xml(
    *,
    network_file: Path,
    out_dir: Path,
    name: str,
    mode_map: dict[str, list[str]],
    crs_override: str | None = None,
) -> dict[str, Any]:
    """Write SUMO nodes, edges, connections, types and the sidecar for one MATSim network."""
    source = Path(network_file)
    out_dir.mkdir(parents=True, exist_ok=True)
    skeleton, nodes, links = read_network(source)
    crs = crs_override or network_crs(skeleton)
    check_lossless_guards(nodes, links)
    unknown = sorted({m for link in links.values() for m in link_modes(link["xml"]) if m not in mode_map})
    if unknown:
        raise MatsimImportBlocked("unmapped_modes", f"modes without a SUMO vehicle class mapping: {unknown}")

    node_classes = _class_map(nodes, "node")
    link_classes = _class_map(links, "link")
    sorted_attrs = all(
        [n for n, _, _ in e["attrs"]] == sorted(n for n, _, _ in e["attrs"]) for e in [*nodes.values(), *links.values()]
    )
    node_segments = sorted({n["seg"] for n in nodes.values()})
    link_segments = sorted({link["seg"] for link in links.values()})
    if len(node_segments) != 1 or len(link_segments) != 1:
        raise MatsimImportBlocked(
            "interleaved_blocks", "node or link blocks are interleaved with other text; this layout is not supported"
        )

    typemap: dict[str, str] = {}
    typemap_file = _find_typemap()
    if typemap_file:
        for t in ET.parse(typemap_file).getroot().iter("type"):
            if t.get("priority") is not None:
                typemap[t.get("id")] = t.get("priority")

    stats: collections.Counter[str] = collections.Counter()
    adjustments: dict[str, list[str]] = collections.defaultdict(list)

    loops = [lid for lid, link in links.items() if link["xml"]["from"] == link["xml"]["to"]]
    aux: dict[str, tuple[str, str, str]] = {}
    all_ids = set(nodes) | set(links)
    for lid in loops:
        aux_id, ret_id = f"{lid}__loop", f"{lid}__loop_return"
        if aux_id in all_ids or ret_id in all_ids:
            raise MatsimImportBlocked("generated_id_collision", f"generated id collides with a MATSim id: {aux_id}")
        aux[lid] = (aux_id, ret_id, links[lid]["xml"]["from"])

    def xy(nid: str) -> tuple[float, float]:
        return float(nodes[nid]["xml"]["x"]), float(nodes[nid]["xml"]["y"])

    xs = [float(n["xml"]["x"]) for n in nodes.values()] + [xy(nid)[0] + LOOP_SIZE for _, _, nid in aux.values()]
    ys = [float(n["xml"]["y"]) for n in nodes.values()] + [xy(nid)[1] + LOOP_SIZE for _, _, nid in aux.values()]
    conv = (min(xs), min(ys), max(xs), max(ys)) if xs else (0.0, 0.0, 0.0, 0.0)
    proj, orig = "!", conv
    if crs and xs:
        from pyproj import CRS, Transformer

        proj = " ".join(p for p in CRS.from_user_input(crs).to_proj4().split() if p != "+type=crs")
        lons, lats = Transformer.from_crs(crs, "EPSG:4326", always_xy=True).transform(xs, ys)
        orig = (min(lons), min(lats), max(lons), max(lats))
    elif not crs:
        adjustments["no_coordinate_reference_system_net_has_no_projection"].append(str(source))

    nod = out_dir / f"{name}.nod.xml"
    with open(nod, "w", encoding="utf-8", newline="\n") as fo:
        fo.write("<nodes>\n")
        fo.write(
            f'    <location netOffset="0.00,0.00" convBoundary="{",".join(f"{v:.2f}" for v in conv)}" '
            f'origBoundary="{",".join(f"{v:.6f}" for v in orig)}" projParameter={quoteattr(proj)}/>\n'
        )
        for nid, node in nodes.items():
            x = node["xml"]
            parts = [f"id={quoteattr(nid)}", f"x={quoteattr(x['x'])}", f"y={quoteattr(x['y'])}"]
            if "z" in x:
                parts.append(f"z={quoteattr(x['z'])}")
            jtype = next((v for k, _, v in node["attrs"] if k == "type"), x.get("type"))
            if jtype in NATIVE_JUNCTION_TYPES:
                parts.append(f"type={quoteattr(jtype)}")
                stats[f"junction_type_from_matsim:{jtype}"] += 1
            elif jtype is not None:
                stats[f"junction_type_left_to_netconvert:{jtype}"] += 1
            params = [(f"matsim:{k}", v) for k, v in x.items() if k not in NODE_NATIVE]
            params += [(f"matsim:attr:{k}", v) for k, _, v in node["attrs"]]
            fo.write(f"    <node {' '.join(parts)}>\n{_param_lines(params, '        ')}    </node>\n")
        for lid, (aux_id, _, nid) in aux.items():
            x0, y0 = xy(nid)
            fo.write(
                f'    <node id={quoteattr(aux_id)} x="{_fmt(x0 + LOOP_SIZE)}" y="{_fmt(y0 + LOOP_SIZE)}">\n'
                f'        <param key="matsim:artificial" value="self-loop-node"/>\n'
                f"        <param key=\"matsim:loopLink\" value={quoteattr(lid)}/>\n    </node>\n"
            )
        fo.write("</nodes>\n")

    def edge_type(link: dict[str, Any]) -> str | None:
        return next((v for k, _, v in link["attrs"] if k == "type"), link["xml"].get("type")) or None

    typ = out_dir / f"{name}.typ.xml"
    with open(typ, "w", encoding="utf-8", newline="\n") as fo:
        fo.write("<types>\n")
        for t in sorted({t for link in links.values() if (t := edge_type(link))}):
            priority = typemap.get(t)
            stats["edge_types_with_sumo_priority" if priority else "edge_types_without_priority"] += 1
            fo.write(f"    <type id={quoteattr(t)}" + (f' priority="{priority}"' if priority else "") + "/>\n")
        fo.write("</types>\n")

    def allow_of(xml: dict[str, str]) -> str:
        return " ".join(sorted({c for m in link_modes(xml) for c in mode_map[m]}))

    edg = out_dir / f"{name}.edg.xml"
    with open(edg, "w", encoding="utf-8", newline="\n") as fo:
        fo.write("<edges>\n")
        for lid, link in links.items():
            x = link["xml"]
            attrs = {k: v for k, _, v in link["attrs"]}
            length = float(x["length"])
            if length < MIN_LENGTH:
                adjustments["length_raised_to_0.1"].append(lid)
                length = MIN_LENGTH
            lanes_value = float(x["permlanes"])
            lanes = max(1, int(round(lanes_value)))
            if lanes != lanes_value:
                adjustments["permlanes_rounded"].append(lid)
            speed = float(x["freespeed"])
            if speed <= 0:
                adjustments["freespeed_raised_to_0.01"].append(lid)
                speed = 0.01
            allow = allow_of(x)
            if not allow:
                adjustments["no_modes"].append(lid)
            if "modes" not in x:
                adjustments["modes_missing_used_dtd_default_car"].append(lid)
            to = x["to"]
            shape = ""
            if lid in aux:
                to = aux[lid][0]
                x0, y0 = xy(aux[lid][2])
                shape = (
                    f' shape="{_fmt(x0)},{_fmt(y0)} {_fmt(x0 + LOOP_SIZE)},{_fmt(y0)} '
                    f'{_fmt(x0 + LOOP_SIZE)},{_fmt(y0 + LOOP_SIZE)}"'
                )
            parts = [
                f"id={quoteattr(lid)}", f"from={quoteattr(x['from'])}", f"to={quoteattr(to)}",
                f'numLanes="{lanes}"', f'speed="{_fmt(speed)}"', f'length="{_fmt(length)}"',
                f"allow={quoteattr(allow)}" if allow else 'disallow="all"',
            ]
            if attrs.get("name"):
                parts.append(f"name={quoteattr(attrs['name'])}")
            if edge_type(link):
                parts.append(f"type={quoteattr(edge_type(link))}")
            params = [(f"matsim:{k}", v) for k, v in x.items() if k not in LINK_NATIVE]
            if lid in aux:
                params.append(("matsim:to", x["to"]))
            params += [(f"matsim:attr:{k}", v) for k, _, v in link["attrs"]]
            fo.write(f"    <edge {' '.join(parts)}{shape}>\n{_param_lines(params, '        ')}    </edge>\n")
        for lid, (aux_id, ret_id, nid) in aux.items():
            x = links[lid]["xml"]
            x0, y0 = xy(nid)
            lanes = max(1, int(round(float(x["permlanes"]))))
            allow = allow_of(x)
            fo.write(
                f"    <edge id={quoteattr(ret_id)} from={quoteattr(aux_id)} to={quoteattr(nid)} "
                f'numLanes="{lanes}" speed="{_fmt(float(x["freespeed"]))}" length="{MIN_LENGTH}" '
                + (f"allow={quoteattr(allow)}" if allow else 'disallow="all"')
                + f' shape="{_fmt(x0 + LOOP_SIZE)},{_fmt(y0 + LOOP_SIZE)} {_fmt(x0)},{_fmt(y0 + LOOP_SIZE)} '
                f'{_fmt(x0)},{_fmt(y0)}">\n'
                f'        <param key="matsim:artificial" value="self-loop-return"/>\n'
                f"        <param key=\"matsim:loopLink\" value={quoteattr(lid)}/>\n    </edge>\n"
            )
        fo.write("</edges>\n")

    con = out_dir / f"{name}.con.xml"
    connections = expected_connections(nodes, links, {lid: {"return_edge": v[1]} for lid, v in aux.items()})
    without_shared_mode = _transitions_without_shared_mode(nodes, links)
    if without_shared_mode:
        stats["transitions_without_shared_mode"] = without_shared_mode
    with open(con, "w", encoding="utf-8", newline="\n") as fo:
        fo.write("<connections>\n")
        for sumo_from, sumo_to in connections:
            fo.write(f"    <connection from={quoteattr(sumo_from)} to={quoteattr(sumo_to)}/>\n")
        fo.write("</connections>\n")

    ins, outs = _adjacency(links)
    meta = {
        "format": SIDECAR_FORMAT,
        "source": str(source),
        "source_sha256": sha256_file(source),
        "skeleton": skeleton,
        "node_segment": node_segments,
        "link_segment": link_segments,
        "node_xml_attr_order": _common_order(nodes),
        "link_xml_attr_order": _common_order(links),
        "node_attribute_classes": node_classes,
        "link_attribute_classes": link_classes,
        "attributes_sorted_by_name": sorted_attrs,
        "node_ids": list(nodes),
        "link_ids": list(links),
        "coordinateReferenceSystem": crs,
        "projParameter": proj,
        "mode_map": {m: mode_map[m] for m in sorted({m for link in links.values() for m in link_modes(link["xml"])})},
        "self_loops": {lid: {"aux_node": v[0], "return_edge": v[1], "node": v[2]} for lid, v in aux.items()},
        # netconvert removes nodes without links, so their values are kept here
        "isolated_nodes": {
            nid: {"xml": n["xml"], "attrs": n["attrs"]} for nid, n in nodes.items() if nid not in ins and nid not in outs
        },
    }
    if meta["isolated_nodes"]:
        adjustments["isolated_nodes_kept_in_sidecar_only"] = list(meta["isolated_nodes"])
    meta_file = out_dir / f"{name}.matsim-meta.json"
    meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return {
        "source": str(source),
        "source_sha256": meta["source_sha256"],
        "network_crs": crs,
        "nodes": len(nodes),
        "links": len(links),
        "self_loop_links": len(loops),
        "isolated_nodes": len(meta["isolated_nodes"]),
        "connections_written": len(connections),
        "stats": dict(stats),
        "adjustments": {k: {"count": len(v), "ids": v[:50]} for k, v in adjustments.items()},
        "files": {"nodes": nod, "edges": edg, "connections": con, "types": typ, "sidecar": meta_file},
    }


def _adjacency(links: dict[str, dict[str, Any]]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    ins: dict[str, list[str]] = collections.defaultdict(list)
    outs: dict[str, list[str]] = collections.defaultdict(list)
    for lid, link in links.items():
        outs[link["xml"]["from"]].append(lid)
        ins[link["xml"]["to"]].append(lid)
    return ins, outs


def expected_connections(
    nodes: dict[str, dict[str, Any]], links: dict[str, dict[str, Any]], self_loops: dict[str, dict[str, str]]
) -> list[tuple[str, str]]:
    """One SUMO connection per MATSim transition (in-link -> out-link at a node) whose modes overlap."""
    ins, outs = _adjacency(links)
    modes = {lid: link_modes(link["xml"]) for lid, link in links.items()}
    result = []
    for nid in nodes:
        for i in ins.get(nid, []):
            sumo_from = self_loops[i]["return_edge"] if i in self_loops else i
            result.extend((sumo_from, o) for o in outs.get(nid, []) if modes[i] & modes[o])
    result.extend((lid, loop["return_edge"]) for lid, loop in self_loops.items())
    return result


def _transitions_without_shared_mode(nodes: dict[str, dict[str, Any]], links: dict[str, dict[str, Any]]) -> int:
    ins, outs = _adjacency(links)
    modes = {lid: link_modes(link["xml"]) for lid, link in links.items()}
    return sum(1 for nid in nodes for i in ins.get(nid, []) for o in outs.get(nid, []) if not modes[i] & modes[o])


def netconvert_command(
    netconvert: str, files: dict[str, Path], net_file: Path, log_file: Path, *, internal_links: bool,
    roundabouts_guess: bool,
) -> list[str]:
    return [
        netconvert, "-n", str(files["nodes"]), "-e", str(files["edges"]), "-x", str(files["connections"]),
        "-t", str(files["types"]), "-o", str(net_file),
        "--offset.disable-normalization", "true",
        "--no-internal-links", "false" if internal_links else "true",
        "--precision", str(PRECISION),
        "--output.street-names", "true",
        "--junctions.join", "false", "--geometry.remove", "false", "--edges.join", "false",
        "--remove-edges.isolated", "false", "--tls.guess", "false", "--ramps.guess", "false",
        "--ramps.guess-acceleration-lanes", "false",
        "--roundabouts.guess", "true" if roundabouts_guess else "false",
        "--no-turnarounds.geometry", "false",
        "--log", str(log_file),
    ]


def _netconvert_messages(log_file: Path) -> dict[str, int]:
    messages: collections.Counter[str] = collections.Counter()
    if log_file.exists():
        for line in log_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith(("Warning:", "Error:")):
                messages[re.sub(r"'[^']*'", "'%'", line)[:160]] += 1
    return dict(messages.most_common())


def _read_sumo_net(path: Path):
    junctions: dict[str, dict[str, Any]] = {}
    edges: dict[str, dict[str, Any]] = {}
    connections: set[tuple[str, str]] = set()
    location = None
    current = None
    with open_text(path) as handle:
        for event, element in ET.iterparse(handle, events=("start", "end")):
            if event == "start":
                if element.tag in ("junction", "edge"):
                    current = {"attrib": dict(element.attrib), "params": {}, "lanes": []}
                continue
            if element.tag == "param" and current is not None:
                current["params"][element.get("key")] = element.get("value")
            elif element.tag == "lane" and current is not None:
                current["lanes"].append(dict(element.attrib))
            elif element.tag == "junction":
                if not current["attrib"]["id"].startswith(":"):
                    junctions[current["attrib"]["id"]] = current
                current = None
                element.clear()
            elif element.tag == "edge":
                if current["attrib"].get("function") != "internal":
                    edges[current["attrib"]["id"]] = current
                current = None
                element.clear()
            elif element.tag == "connection":
                if not element.get("from", "").startswith(":"):
                    connections.add((element.get("from"), element.get("to")))
                element.clear()
            elif element.tag == "location":
                location = dict(element.attrib)
    return junctions, edges, connections, location


def _split_params(params: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    xml = {k[len("matsim:"):]: v for k, v in params.items() if k.startswith("matsim:") and not k.startswith("matsim:attr:")}
    attrs = {k[len("matsim:attr:"):]: v for k, v in params.items() if k.startswith("matsim:attr:")}
    return xml, attrs


def verify_roundtrip(*, net_file: Path, sidecar_file: Path, source_file: Path, rebuilt_file: Path) -> dict[str, Any]:
    """Rebuild the MATSim network from the SUMO net and sidecar, then compare it with the source."""
    from sumolib.net.lane import get_allowed

    source = Path(source_file)
    if Path(rebuilt_file).resolve() in {source.resolve(), Path(net_file).resolve(), Path(sidecar_file).resolve()}:
        raise ValueError("refusing to overwrite an input")
    meta = json.loads(Path(sidecar_file).read_text(encoding="utf-8"))
    if meta.get("format") != SIDECAR_FORMAT:
        raise ValueError(f"sidecar format must be {SIDECAR_FORMAT!r}")
    junctions, edges, conns, location = _read_sumo_net(Path(net_file))
    problems: dict[str, list[str]] = collections.defaultdict(list)

    node_blocks, link_blocks = [], []
    for nid in meta["node_ids"]:
        junction = junctions.get(nid)
        if junction is None and nid in meta.get("isolated_nodes", {}):
            kept = meta["isolated_nodes"][nid]
            xml, attrs = dict(kept["xml"]), {k: v for k, _, v in kept["attrs"]}
        elif junction is None:
            problems["node_missing_in_sumo"].append(nid)
            continue
        else:
            xml, attrs = _split_params(junction["params"])
        xml["id"] = nid
        node_blocks.append(write_block("node", meta["node_xml_attr_order"], xml, attrs,
                                       meta["node_attribute_classes"], meta["attributes_sorted_by_name"]))
    for lid in meta["link_ids"]:
        edge = edges.get(lid)
        if edge is None:
            problems["link_missing_in_sumo"].append(lid)
            continue
        xml, attrs = _split_params(edge["params"])
        xml.setdefault("to", edge["attrib"]["to"])
        xml["id"], xml["from"] = lid, edge["attrib"]["from"]
        link_blocks.append(write_block("link", meta["link_xml_attr_order"], xml, attrs,
                                       meta["link_attribute_classes"], meta["attributes_sorted_by_name"]))
    skeleton = meta["skeleton"]
    out = Path(rebuilt_file)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="") as handle:
        handle.write(skeleton[0] + "".join(node_blocks) + skeleton[1] + "".join(link_blocks) + "".join(skeleton[2:]))

    byte_identical = sha256_file(source) == sha256_file(out)
    source_nodes, source_links = canonical_values(source)
    out_nodes, out_links = canonical_values(out)
    value_identical = source_nodes == out_nodes and source_links == out_links
    if not value_identical:
        problems["node_value_diff"].extend(k for k in set(source_nodes) | set(out_nodes)
                                           if source_nodes.get(k) != out_nodes.get(k))
        problems["link_value_diff"].extend(k for k in set(source_links) | set(out_links)
                                           if source_links.get(k) != out_links.get(k))

    mode_map = meta["mode_map"]
    worst: dict[str, float] = collections.defaultdict(float)
    for nid in meta["node_ids"]:
        junction = junctions.get(nid)
        if not junction:
            continue
        for axis in ("x", "y"):
            delta = abs(float(junction["attrib"][axis]) - float(junction["params"][f"matsim:{axis}"]))
            worst[f"junction_{axis}"] = max(worst[f"junction_{axis}"], delta)
        jtype = junction["params"].get("matsim:attr:type", junction["params"].get("matsim:type"))
        if jtype in NATIVE_JUNCTION_TYPES and junction["attrib"]["type"] != jtype:
            problems["junction_type_changed"].append(f"{nid}:{jtype}->{junction['attrib']['type']}")
    for lid in meta["link_ids"]:
        edge = edges.get(lid)
        if not edge:
            continue
        p = edge["params"]
        want_length = max(float(p["matsim:length"]), MIN_LENGTH)
        want_lanes = max(1, int(round(float(p["matsim:permlanes"]))))
        want_allow = {c for m in link_modes({"modes": p["matsim:modes"]} if "matsim:modes" in p else {})
                      for c in mode_map[m]}
        if len(edge["lanes"]) != want_lanes:
            problems["lane_count_diff"].append(lid)
        for lane in edge["lanes"]:
            if lane.get("acceleration") == "1":
                problems["lane_marked_acceleration_by_netconvert"].append(lane["id"])
            worst["lane_length"] = max(worst["lane_length"], abs(float(lane["length"]) - want_length))
            worst["lane_speed"] = max(worst["lane_speed"], abs(float(lane["speed"]) - float(p["matsim:freespeed"])))
            if set(get_allowed(lane.get("allow"), lane.get("disallow"))) != want_allow:
                problems["lane_allow_diff"].append(f"{lane['id']}:{lane.get('allow') or lane.get('disallow')}")
        if p.get("matsim:attr:name") and edge["attrib"].get("name") != p["matsim:attr:name"]:
            problems["edge_name_diff"].append(lid)
        want_type = p.get("matsim:attr:type", p.get("matsim:type"))
        if want_type and edge["attrib"].get("type") != want_type:
            problems["edge_type_diff"].append(lid)
    link_ids, node_ids = set(meta["link_ids"]), set(meta["node_ids"])
    extra_edges = [e for e, v in edges.items() if e not in link_ids and "matsim:artificial" not in v["params"]]
    extra_junctions = [j for j, v in junctions.items() if j not in node_ids and "matsim:artificial" not in v["params"]]

    _, nodes, links = read_network(source)
    want = set(expected_connections(nodes, links, meta["self_loops"]))
    missing = sorted(want - conns)
    extra = sorted(conns - want)
    return {
        "source": str(source),
        "source_sha256": sha256_file(source),
        "net": str(net_file),
        "net_sha256": sha256_file(Path(net_file)),
        "rebuilt": str(out),
        "rebuilt_sha256": sha256_file(out),
        "byte_identical": byte_identical,
        "value_identical": value_identical,
        "nodes_source": len(nodes),
        "links_source": len(links),
        "junctions_sumo": len(junctions),
        "edges_sumo": len(edges),
        "unexpected_sumo_edges": extra_edges[:50],
        "unexpected_sumo_junctions": extra_junctions[:50],
        "native_max_abs_diff": dict(worst),
        "connections_expected": len(want),
        "connections_sumo": len(conns),
        "connections_missing": {"count": len(missing), "sample": missing[:50]},
        "connections_extra": {"count": len(extra), "sample": extra[:50]},
        "location": location,
        "problems": {k: {"count": len(v), "sample": v[:30]} for k, v in problems.items()},
    }


def roundtrip_reasons(roundtrip: dict[str, Any]) -> list[str]:
    """Reason codes that stop a roundtrip from counting as lossless; empty when it does."""
    reasons = []
    if not roundtrip["value_identical"]:
        reasons.append("rebuilt_values_differ")
    problems = roundtrip["problems"]
    for code in ("node_missing_in_sumo", "link_missing_in_sumo", *BLOCKING_NATIVE_PROBLEMS):
        if problems.get(code, {}).get("count"):
            reasons.append(code)
    if roundtrip["connections_missing"]["count"] or roundtrip["connections_extra"]["count"]:
        reasons.append("connections_differ_from_matsim_transitions")
    if roundtrip["unexpected_sumo_edges"] or roundtrip["unexpected_sumo_junctions"]:
        reasons.append("unexpected_sumo_elements")
    return reasons


def _check_new_output_dir(output_dir: Path, inputs: list[Path]) -> None:
    if output_dir.exists() and (not output_dir.is_dir() or any(output_dir.iterdir())):
        raise ValueError(f"output_dir must be a new or empty directory: {output_dir}")
    for item in inputs:
        if item.resolve().is_relative_to(output_dir.resolve()):
            raise ValueError(f"output_dir must not contain an input: {item}")


def _artifact(role: str, path: Path, media_type: str) -> dict[str, Any]:
    return {"role": role, "path": str(path), "sha256": sha256_file(path), "media_type": media_type}


def import_matsim_network(
    *,
    network_file: str | Path,
    output_dir: str | Path,
    name: str = "network",
    boundary_file: str | Path | None = None,
    boundary_crs: str = "EPSG:4326",
    rule: RegionRule = "touch",
    exclude_modes: str | list[str] | None = None,
    network_crs: str | None = None,
    mode_map_file: str | Path | None = None,
    internal_links: bool = False,
    roundabouts_guess: bool = False,
    netconvert_binary: str | None = None,
    timeout_seconds: float = 3600.0,
) -> dict[str, Any]:
    """Extract (optional), convert, and roundtrip-check one MATSim network into a new directory.

    Status is ``measured`` when the roundtrip shows no loss, ``no_effect`` when
    the extract keeps no link, and ``blocked`` otherwise, with reason codes.
    """
    source = Path(network_file).expanduser().resolve()
    out_root = Path(output_dir).expanduser().resolve()
    boundary = Path(boundary_file).expanduser().resolve() if boundary_file else None
    mode_map_path = Path(mode_map_file).expanduser().resolve() if mode_map_file else None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise ValueError("name must be a plain file stem: letters, digits, '_', '.', '-'")
    if rule not in ("touch", "inside"):
        raise ValueError("rule must be touch or inside")
    inputs = [p for p in (source, boundary, mode_map_path) if p is not None]
    for item in inputs:
        if not item.is_file():
            raise ValueError(f"input must be an existing local file: {item}")
    _check_new_output_dir(out_root, inputs)
    excluded = sorted(parse_mode_list(exclude_modes))
    mode_map = load_mode_map(mode_map_path)

    report: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "status": "blocked",
        "reasons": [],
        "claim_boundary": CLAIM_BOUNDARY,
        "inputs": {
            "network": str(source),
            "network_sha256": sha256_file(source),
            "boundary": str(boundary) if boundary else None,
            "boundary_sha256": sha256_file(boundary) if boundary else None,
            "mode_map_file": str(mode_map_path) if mode_map_path else None,
        },
        "options": {
            "name": name, "boundary_crs": boundary_crs if boundary else None, "rule": rule if boundary else None,
            "exclude_modes": excluded, "network_crs": network_crs, "internal_links": internal_links,
            "roundabouts_guess": roundabouts_guess,
        },
        "extract": None,
        "convert": None,
        "netconvert": None,
        "roundtrip": None,
        "findings": [],
        "artifacts": [],
    }
    out_root.mkdir(parents=True, exist_ok=True)
    report_file = out_root / f"{name}.import-report.json"

    def finish(status: str, reasons: list[str]) -> dict[str, Any]:
        report["status"] = status
        report["reasons"] = reasons
        report_file.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        return {**report, "report_file": str(report_file)}

    try:
        convert_source = source
        if boundary is not None or excluded:
            extract_file = out_root / "source" / f"{name}.output_network.xml"
            extract = extract_matsim_region(
                network_file=source, output_file=extract_file, boundary_file=boundary, boundary_crs=boundary_crs,
                rule=rule, exclude_modes=excluded, crs_override=network_crs,
            )
            report["extract"] = extract
            report["artifacts"].append(_artifact("matsim-extract", extract_file, "application/xml"))
            if extract["extract_links"] == 0:
                return finish("no_effect", ["extract_selected_no_links"])
            convert_source = extract_file

        sumo_dir = out_root / "sumo"
        converted = write_sumo_plain_xml(
            network_file=convert_source, out_dir=sumo_dir, name=name, mode_map=mode_map, crs_override=network_crs,
        )
        files = converted.pop("files")
        report["convert"] = converted
        for role, path in files.items():
            report["artifacts"].append(_artifact(
                "matsim-sidecar" if role == "sidecar" else f"sumo-plain-{role}", path,
                "application/json" if role == "sidecar" else "application/xml",
            ))
        for code, item in converted["adjustments"].items():
            report["findings"].append({"code": code, "count": item["count"], "sample": item["ids"][:10]})
    except MatsimImportBlocked as exc:
        report["findings"].append({"code": exc.code, "detail": exc.detail})
        return finish("blocked", [exc.code])

    netconvert = netconvert_binary or find_netconvert()
    if not netconvert:
        return finish("blocked", ["netconvert_not_found"])
    net_file = sumo_dir / f"{name}.net.xml.gz"
    log_file = sumo_dir / f"{name}.netconvert.log"
    command = netconvert_command(netconvert, files, net_file, log_file, internal_links=internal_links,
                                 roundabouts_guess=roundabouts_guess)
    result = run_command(command, timeout_seconds=timeout_seconds)
    report["netconvert"] = {
        "command": command,
        "status": result.status,
        "returncode": result.returncode,
        "error": result.error,
        "stderr_tail": result.stderr[-2000:],
        "messages": _netconvert_messages(log_file),
    }
    if log_file.exists():
        report["artifacts"].append(_artifact("netconvert-log", log_file, "text/plain"))
    if result.status != "pass" or not net_file.is_file():
        return finish("blocked", ["netconvert_failed"])
    report["artifacts"].append(_artifact("sumo-net", net_file, "application/gzip"))

    rebuilt_file = out_root / "roundtrip" / f"{name}.rebuilt_network.xml"
    roundtrip = verify_roundtrip(net_file=net_file, sidecar_file=files["sidecar"], source_file=convert_source,
                                 rebuilt_file=rebuilt_file)
    report["roundtrip"] = roundtrip
    report["artifacts"].append(_artifact("matsim-rebuilt", rebuilt_file, "application/xml"))
    if roundtrip["value_identical"] and not roundtrip["byte_identical"]:
        report["findings"].append({"code": "rebuilt_bytes_differ_values_identical",
                                   "detail": "the rebuilt file has the source values in a different text layout"})
    junction_changes = roundtrip["problems"].get("junction_type_changed")
    if junction_changes:
        report["findings"].append({
            "code": "junction_type_changed_by_netconvert", "count": junction_changes["count"],
            "sample": junction_changes["sample"][:10],
            "detail": "netconvert set its own junction type; the MATSim value stays in the matsim:* param",
        })
    reasons = roundtrip_reasons(roundtrip)
    return finish("blocked" if reasons else "measured", reasons)
