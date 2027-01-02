"""A page on which a person settles the lanes that photo, official table and network do not agree on.

``lane_readings`` leaves open what two independent sources do not say alike. ``write_decision_page`` puts these approaches on one page that works
from a folder, without a server: the photos of ``approach_photos``, links to other views of the place, and buttons. The person counts first, without
seeing any number, and then sees what the network, the readers and the official table have, and decides. So the count is a check of the readers
as well. The answers are kept in the browser and copied or saved as a file, which ``astra network lane-audit`` takes as ``person_file``.

**Links** (``links``): a label and an address with ``{lat}``, ``{lon}``, ``{heading}`` and ``{back_lat}``, ``{back_lon}``, a place 10 m before the stop line.
They are for a second look. Whether numbers read off a service may go into a network is for its terms to say; without a list only OpenStreetMap is linked. The
answers tell which links were opened.
"""
from __future__ import annotations

import html
import json
import math
import shutil
from pathlib import Path
from typing import Any

from ..artifact_io import write_json_atomic
from ..candidate_contracts import file_sha256
from .approach_photos import PHOTO_SCHEMA

_LINKS = [{"label": "OpenStreetMap", "url": "https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=20/{lat}/{lon}"}]
_BEFORE_M = 10.0


def write_decision_page(*, audit_file: str | Path, photos_dir: str | Path, output_dir: str | Path, links: list[dict[str, str]] | None = None,
                        limit: int | None = None) -> dict[str, Any]:
    """Write ``<output_dir>/index.html`` with the open approaches of a ``lane-audit.json`` and copies of their photos.

    ``photos_dir`` is the output of ``astra review approaches``. ``limit`` keeps the page short; what is left out is named in the result.
    """
    audit_file, photos_dir, output_dir = Path(audit_file).resolve(strict=True), Path(photos_dir).resolve(strict=True), Path(output_dir).resolve()
    if (output_dir / "index.html").exists():
        raise ValueError("output_dir already holds a page")
    drawn = json.loads((photos_dir / "approaches.json").read_text(encoding="utf-8"))
    if drawn.get("schema") != PHOTO_SCHEMA:
        raise ValueError("photos_dir holds no approach photos")
    links = _LINKS if links is None else links
    if any(not link.get("label") or not str(link.get("url", "")).startswith("https://") for link in links):
        raise ValueError("a link has a label and an https address")
    rows = [row for row in json.loads(audit_file.read_text(encoding="utf-8"))["rows"] if row["verdict"] in {"open", "refuted"}]
    pictures = {row["approach"]: row for row in drawn["approaches"]}
    shown, left_out = rows[:limit], rows[limit:] if limit else []
    (output_dir / "photos").mkdir(parents=True, exist_ok=True)
    items = []
    for row in shown:
        for key in ("near", "back"):
            shutil.copyfile(photos_dir / pictures[row["approach"]][key], output_dir / pictures[row["approach"]][key])
        items.append({"id": row["approach"], "near": pictures[row["approach"]]["near"], "back": pictures[row["approach"]]["back"], "network": row["car_lanes_in_network"],
                      "readers": row.get("cars"), "official": row.get("official"), "links": [_address(link["url"], row) for link in links]})
    credit = "; ".join(dict.fromkeys(f"{source['attribution']}, {source['licence']}" for source in drawn["imagery"]))
    # In a script only "</" could end the text early.
    data = json.dumps({"items": items, "links": [link["label"] for link in links], "schema": "astra.lane-readings/v1"}).replace("<", "\\u003c")
    (output_dir / "index.html").write_text(_PAGE.replace("@CREDIT@", html.escape(credit)).replace("@DATA@", data), encoding="utf-8")
    report = {"status": "measured" if items else "no_effect", "approaches": len(items), "left_out": [row["approach"] for row in left_out], "audit_file": str(audit_file),
              "audit_sha256": file_sha256(audit_file), "page": str(output_dir / "index.html"), "links": links}
    write_json_atomic(output_dir / "page.json", report)
    return report


def _address(pattern: str, row: dict[str, Any]) -> str:
    """A link for one approach."""
    lat, lon, heading = float(row["lat"]), float(row["lon"]), float(row["heading_deg"])
    back = math.radians(heading)
    values = {"lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "heading": str(round((heading + 180.0) % 360.0 - 180.0)),
              "back_lat": f"{lat - _BEFORE_M * math.cos(back) / 110_574.0:.6f}", "back_lon": f"{lon - _BEFORE_M * math.sin(back) / (111_320.0 * math.cos(math.radians(lat))):.6f}"}
    for name, value in values.items():
        pattern = pattern.replace("{" + name + "}", value)
    return pattern


_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Count the lanes</title>
<style>
:root{--bg:#f2f2f7;--card:#fff;--fg:#1c1c1e;--soft:#6c6c70;--line:#d8d8dd;--tint:#0a7f78;--on:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#000;--card:#1c1c1e;--fg:#f2f2f7;--soft:#a1a1a8;--line:#38383a;--tint:#4fc9c0;--on:#00201e;color-scheme:dark}}
*{box-sizing:border-box}[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--fg);font:17px/1.45 system-ui,sans-serif}
main{max-width:1100px;margin:0 auto;padding:12px 16px 32px}
header{display:flex;justify-content:space-between;align-items:baseline;gap:12px}h1{font-size:26px;margin:0 0 8px}#count,footer,.soft{color:var(--soft);font-size:15px}
#work{display:grid;gap:14px}@media (min-width:860px){#work{grid-template-columns:3fr 2fr;align-items:start}}
.card{background:var(--card);border-radius:14px;padding:14px;min-width:0}#view{overflow:auto;max-height:75vh;background:#111;border-radius:8px}#pic{display:block;width:100%}
#view.big #pic{width:220%;max-width:none}.row{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}
button,.row a{font:600 17px/1 system-ui,sans-serif;min-height:46px;padding:0 14px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer}
.row a{display:inline-flex;align-items:center;color:var(--tint);text-decoration:none}button.main{background:var(--tint);border-color:var(--tint);color:var(--on)}
button:focus-visible,a:focus-visible{outline:3px solid var(--tint);outline-offset:2px}h2{font-size:20px;margin:0 0 6px}dl{display:grid;grid-template-columns:1fr auto;gap:4px 12px;margin:0 0 12px}dt{color:var(--soft)}dd{margin:0;font-weight:600}
textarea{width:100%;height:90px;margin-top:8px;border-radius:10px;border:1px solid var(--line);background:var(--bg);color:var(--fg);padding:8px}
</style></head><body><main>
<header><h1>Count the lanes</h1><span id="count"></span></header>
<div id="work"><section class="card"><div id="view"><img id="pic" alt="Aerial photo of the approach"></div>
<div class="row"><button type="button" id="near">Near</button><button type="button" id="back">Further back</button><button type="button" id="zoom">Larger</button><span id="links" class="row" style="margin:0"></span></div></section>
<section class="card"><div id="ask"><h2>How many lanes for cars lie before the stop line on the road with the red dots?</h2>
<p class="soft">Cars drive upwards; only that direction counts. No bus or cycle lanes, no parked cars. The white line on the ground counts, not the red triangles.</p>
<div class="row" id="keys"></div></div>
<div id="tell" hidden><dl><dt>You counted</dt><dd id="you"></dd><dt>The network has</dt><dd id="network"></dd><dt>Read off the photo</dt><dd id="readers"></dd><dt>Official table</dt><dd id="official"></dd></dl>
<div class="row"><button type="button" class="main" id="keep"></button><button type="button" id="change">Another number</button></div></div>
<div class="row"><button type="button" id="prev">Previous</button><button type="button" id="next">Next</button></div>
<div class="row"><button type="button" id="save">Save the answers</button><button type="button" id="copy">Copy them</button></div><textarea id="text" readonly aria-label="The answers"></textarea></section></div>
<footer>@CREDIT@</footer></main>
<script type="application/json" id="data">@DATA@</script>
<script>
const $ = id => document.getElementById(id), data = JSON.parse($("data").textContent), items = data.items, KEY = "astra-lanes:" + location.pathname
let answers = {}, at = 0, redo = false, view = "near"
try { answers = JSON.parse(localStorage.getItem(KEY) || "{}") } catch {}
const word = n => n == null ? "cannot be told" : String(n), opened = {}
for (const n of [1, 2, 3, 4, 5, 6, 7, 8, null]) {
  const b = document.createElement("button"); b.type = "button"; b.textContent = n ?? "Cannot be told"; b.onclick = () => answer(n); $("keys").append(b)
}
function file() {
  return JSON.stringify({ schema: data.schema, reader: "person", readings: items.filter(i => answers[i.id] && "final" in answers[i.id]).map(i => {
    const a = answers[i.id]
    return { id: i.id, cars: a.final ?? 0, sure: a.final == null ? "no" : "clear", counted_first: a.first, links_opened: a.links || [], seen: "" } }) }, null, 1)
}
function keep() { try { localStorage.setItem(KEY, JSON.stringify(answers)) } catch {} show() }
function answer(n) {
  const id = items[at].id, a = answers[id]
  answers[id] = a ? { ...a, final: n } : { first: n, links: opened[id] || [] }
  redo = false; keep()
}
function show() {
  const done = items.filter(i => answers[i.id] && "final" in answers[i.id]).length, item = items[at]
  $("count").textContent = item ? `${at + 1} of ${items.length}, ${done} decided` : `${done} of ${items.length} decided`
  $("text").value = file(); $("prev").disabled = at === 0; $("next").disabled = at >= items.length - 1
  if (!item) return
  const a = answers[item.id], tell = Boolean(a) && !redo
  if ($("pic").getAttribute("src") !== item[view]) $("pic").src = item[view]
  $("ask").hidden = tell; $("tell").hidden = !tell
  $("links").replaceChildren(...item.links.map((url, n) => { const l = document.createElement("a"); l.href = url; l.target = "_blank"; l.rel = "noopener"; l.textContent = data.links[n]
    l.onclick = () => { const s = new Set(opened[item.id] || []); s.add(data.links[n]); opened[item.id] = [...s]; if (answers[item.id]) { answers[item.id].links = [...new Set([...(answers[item.id].links || []), ...s])]; keep() } }; return l }))
  if (!tell) return
  const mine = "final" in a ? a.final : a.first
  $("you").textContent = word(a.first); $("network").textContent = item.network; $("readers").textContent = word(item.readers); $("official").textContent = item.official ?? "none"
  $("keep").textContent = mine == null ? "Leave it open" : mine === item.network ? `Keep ${mine}` : `Make it ${mine}`
}
function go(n) { at = Math.max(0, Math.min(items.length - 1, n)); redo = false; view = "near"; $("view").classList.remove("big"); show() }
$("keep").onclick = () => { const a = answers[items[at].id]; if (!("final" in a)) a.final = a.first; keep(); go(at + 1) }
$("change").onclick = () => { redo = true; show() }
$("prev").onclick = () => go(at - 1); $("next").onclick = () => go(at + 1)
$("near").onclick = () => { view = "near"; show() }; $("back").onclick = () => { view = "back"; show() }; $("zoom").onclick = () => $("view").classList.toggle("big")
$("copy").onclick = async () => { try { await navigator.clipboard.writeText(file()) } catch { $("text").select() } }
$("save").onclick = () => { const l = document.createElement("a"); l.href = URL.createObjectURL(new Blob([file()], { type: "application/json" })); l.download = "person.json"; l.click() }
go(Math.max(0, items.findIndex(i => !(answers[i.id] && "final" in answers[i.id]))))
</script></body></html>
"""
