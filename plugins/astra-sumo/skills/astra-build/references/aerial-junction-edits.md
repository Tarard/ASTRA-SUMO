# Junctions against aerial photos

Optional. Use it when the area has aerial photos you may use and the build is otherwise finished. ASTRA draws; you
read the photos. Nothing in ASTRA recognises road markings.

## 1. Draw the views

`astra review junctions <request.json> --json`:

```json
{"net_file": "<the network to check>", "output_dir": "outputs/area-v1/aerial-views",
 "imagery": {"wms_url": "https://geodienste.hamburg.de/wms_dop_zeitreihe_unbelaubt", "layer": "dop_zeitreihe_unbelaubt",
             "crs": "EPSG:25832", "time": "2026", "resolution_m": 0.2,
             "attribution": "Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung",
             "licence": "dl-de/by-2-0"},
 "junction_ids": ["<junction id>"]}
```

- `imagery` is a WMS 1.3.0 endpoint with a projected CRS in metres, or an image file: `{"path": ..., "crs": ...,
  "bbox": [west, south, east, north], "attribution": ..., "licence": ...}`, the bbox in metres of that CRS. The example is Hamburg's leaf-off
  orthophoto. Keep the attribution with every picture you pass on.
- Give `resolution_m`, the ground resolution the imagery really has (Hamburg's orthophotos: 0.2). A service
  answers any picture size, so check it once: ask for a small square at 1 cm per pixel and measure how wide the
  blocks of equal colour are. `view.json` repeats it as `imagery_resolution_m`. At 0.2 m, lane lines, stop lines,
  islands, queues and the extent of a junction are plain and turn arrows are blobs of a few pixels: read junction
  shape and lane counts from such imagery, and take which lane turns where from another source (a city's lane
  data with `astra network lane-movements`, prescribed-direction signs, OSM `turn:lanes`). Arrows need about
  0.05 to 0.08 m.
- Without `junction_ids` every signalised junction is drawn, the one with most approaches first; `limit` caps the
  number. `margin_m` (45) is the ground shown around the junction, `width_px` (1100) the picture size.
- Each view is a folder `junctions/<n>/` with `aerial.jpg` (the photo alone), `network.png` (the same square with
  the network on it) and `view.json`. Labels: `J` the junction, `A<n>` an approach edge with its lane indices at
  the stop line (0 is the right lane), `X<n>` an exit edge, `N<n>` another junction in the view. `view.json` maps
  every label to its id and lists, per approach lane, whether cars may use it, its width and the exit lanes it
  leads to (`X2:1` is lane 1 of exit X2), and for the junction its type and how far across it is.

## 2. Read each view

Look at `aerial.jpg` first, then at `network.png`, then at `view.json`. In this order:

1. The junction itself. Is the real intersection one junction here, or several (`N<n>` close by with short edges
   between)? Is it about as large as the paved crossing area? Are stop lines where the photo has them?
2. What enters it. Turn pockets and slip lanes in the photo that the approach lacks; lanes the approach has and the
   photo does not.
3. Lanes and connections. Count the lanes at each stop line. Read the arrows: which lane turns, which goes on. A
   lane with an empty `leads_to` leads nowhere.

Trees, shadows, parked vehicles and construction sites hide markings. Write an edit only for what you can see, and
put what you could not see into `seen` of no edit at all.

## 3. Write the edits

```json
{"schema": "astra.aerial-edits/v1", "net_file": "<the network the views were drawn from>",
 "net_sha256": "<its SHA-256, optional>",
 "edits": [
  {"id": "millerntor-a2-through", "junction": "<junction id>", "image": "aerial-views/junctions/001/aerial.jpg",
   "confidence": 0.8, "seen": "Three lanes at the stop line; the middle arrow points straight on.",
   "operation": "add_lane_connection", "params": {"from": "<edge id of A2>", "fromLane": 1, "to": "<edge id of X1>", "toLane": 0}}
 ]}
```

- One typed operation per edit, with the parameters `astra network verify-edit` takes for it:

  | What the photo shows | `operation` | `params` |
  |---|---|---|
  | Several junctions of the network are one intersection | `join_junctions` | `node_ids`, `join_id` |
  | Two junctions with a short road in both directions between them are one | `absorb_reciprocal_fragment` | `node_ids`, `join_id`, `maximum_length_m` |
  | The paved crossing area has another outline | `set_junction_shape` | `node_id`, `shape` (points in network coordinates) |
  | A stop line lies further back | `move_stop_line` | `lane_id`, `end_offset_m` |
  | An approach or exit has another number of lanes | `set_lane_count` | `edge_id`, `num_lanes` |
  | A road runs elsewhere (a slip lane, a bend) | `set_edge_shape` | `edge_id`, `shape` |
  | A lane is wider or narrower | `set_lane_width` | `lane_id`, `width_m` |
  | A lane leads into a road it is not connected to | `add_lane_connection` | `from`, `fromLane`, `to`, `toLane` |
  | A lane does not lead where it is connected to | `delete_lane_connection` | `from`, `fromLane`, `to`, `toLane` |
  | A U-turn the markings exclude | `suppress_turnaround` | `from`, `fromLane`, `to`, `toLane` |

  Use edge, lane and junction ids from `view.json`, never labels. A turn pocket over the last metres only and a
  slip lane as a road of its own need a new edge; the format has no operation for that yet, so name them in your
  report.
- `image` is the picture the edit was read from, relative to the edit file. `confidence` is yours, from 0 to 1:
  0.9 when the marking is plain, 0.6 when it is likely, lower when you infer it.
- Edits apply in the order written, each on the network the edit before it left. An edit that changes the lanes of
  an edge renumbers them: write later edits on that edge with the new indices.

## 4. Apply and check

`astra network aerial-edits <request.json> --json` with `edits_file`, `output_dir` and optional `min_confidence`
(0.6). Every edit is built and checked by `astra network verify-edit` in explore mode; the input network is not
changed. Read `applied`, `left_out` with each reason, and `candidate_net_file`. `aerial-edits.json` has one row per
edit with its `report_file` (the full change report), the lanes outside the edit whose shape changed, road
movements added or lost, new protected-green conflicts and the route check.

A photo shows paint, not rules and not traffic. Say with any result which edits came from photos and their
confidence, and measure the candidate like any other network (`astra network compare`, `astra twin build`).
