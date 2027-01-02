# Lanes at the lights against aerial photos

Optional, after a build, where the area has aerial photos you may use. The number of lanes at a stop line comes from the map. Where the map
is wrong no rule can see it, a look at the road can. ASTRA draws the photos, you read them without knowing what the network has, ASTRA holds the
readings against each other and against the network, and the build takes what counts as evidence and builds again by the same rules.

## 1. Draw

`astra review approaches <request.json> --json`:

```json
{"net_file": "<net_file of the build>", "output_dir": "outputs/area-v1/approaches",
 "imagery": [{"wms_url": "https://geodienste.hamburg.de/wms_dop_zeitreihe_unbelaubt", "layer": "dop_zeitreihe_unbelaubt",
              "crs": "EPSG:25832", "time": "2026", "resolution_m": 0.2,
              "attribution": "Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung", "licence": "dl-de/by-2-0"},
             {"wms_url": "https://geodienste.hamburg.de/wms_dop_zeitreihe_unbelaubt", "layer": "dop_zeitreihe_unbelaubt",
              "crs": "EPSG:25832", "time": "2025", "resolution_m": 0.2,
              "attribution": "Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung", "licence": "dl-de/by-2-0"}]}
```

- `imagery` is as for `astra review junctions`; a list puts several photos side by side, the newest first. Give `resolution_m`, the real
  ground resolution: the photo is then asked for in its own pixels, and lines, arrows and the word BUS can be read at 0.2 m.
- Without `edge_ids` every road for cars that ends at a light is drawn. `bbox` keeps those that end inside.
- `photos/<n>.jpg` shows the last 40 m before the stop line, `photos/<n>-back.jpg` the last 120 m. The cars drive upwards. Red triangles: the
  stop line of the network. Red dots: the middle of the road that is asked for. Blue dots: other roads beside it.
- `network.json` says what the network has. **The reader must not see it.** Move it away before anybody reads.

## 2. Read, twice and blind

Two readers who know neither the network, the map nor each other's answers. Let each work through about 30 approaches in a fresh context with
this page's rules and the two pictures of every approach, and nothing else. Each writes a file:

```json
{"schema": "astra.lane-readings/v1", "reader": "first",
 "readings": [{"id": "0001", "stop_line_m": 0.5, "beyond_island": 0, "sure": "clear", "seen": "Two arrows and a line between them.",
               "lanes": [{"kind": "car", "arrow": "left", "from_m": 35}, {"kind": "car", "arrow": "through;right", "from_m": null}]}]}
```

- `lanes`, from the left to the right: those for upward traffic that lie side by side where the first car stands, 3 m behind the painted stop
  line (without one within 15 m of the triangles: 3 m behind these). The road reaches from the centre line or island to the kerb.
- `kind`: `car`; `bus` when BUS is painted on it or a broad line sets it apart for buses, also where cars that turn right may use it; `cycle`.
- `arrow`: `left`, `through`, `right`, two or three of them with `;`, `none` when there surely is none, `unreadable` when something is there
  that cannot be made out. Never guess.
- `from_m`: how far before the stop line the lane begins with its full width; `null` when it runs on beyond the picture.
- `stop_line_m`: the painted stop line, metres beyond the triangles (before them: negative); `null` when none can be seen.
- `beyond_island`: car lanes that an island parts from this road before the junction and that have no blue dots.
- `works` (`true`): a building site, where the lanes of the day say nothing about the street as it will be. Such a place goes to a person.
- `sure`, of the number of car lanes: `clear`, `likely` (one thing is missing, the width or the other photo settles it), `no` (cannot be told).
- A lane for cars is 2.5 to 3.7 m wide. Lanes left of the centre line belong to the other direction. A street without a centre line has one lane
  in its right half. A wide lane without a line is one lane unless cars wait two abreast. A lane left of an island can belong to the same
  direction: the fronts of the waiting cars show it. Cars parked along the kerb, hatched areas, bus bays and
  yards are no lanes. The newest photo counts, the other ones help where something hides the road.

## 3. Hold them against the network

`astra network lane-audit <request.json> --json` with `network_file`, `readings_files` (the two) and a new `output_dir`. The result says how many
approaches agree with the network, `needs_a_third_reading` and `to_be_checked`; `lane-audit.json` has a row for each. Then:

1. `third_file`: a third reader for every approach with the verdict `third_reading`. Show him the two descriptions without names, and another photo.
2. `checks_file`: for every row `to_be_checked` somebody who knows both numbers and the tags of the map tries to show that the reading is wrong
   (parked cars, a bus lane, lanes of the other direction, a slip road): `{"checks": [{"id": "0007", "stands": true, "why": "..."}]}`. When in
   doubt it does not stand.
3. `map_changes_file` and `photo_date`: when the lane tags of the map last changed under each row to be corrected (the history of the way on the map
   server), and when the photo was taken. A photo does not overrule a map that is newer.
4. `behind_files`: for the corrections only, two more readings: the lanes for cars at 10, 20, 30, 40, 60, 80, 100 and 115 m before the triangles,
   `{"places_m": [...], "readings": [{"id": "0007", "cars": [2, 2, 1, null, ...]}]}`; `null` where it cannot be told and behind a junction.
5. Run the command again into a new directory with these files. `open.json` names what is left for a person. His answers go into `person_file`, in the
   form of a reading; they count before everything else.

**With an official lane table.** `official_file` (`{"<approach>": lanes for cars}`) puts a city's own numbers beside the photo. Where both agree the number is
taken; where they differ, or the photo is silent and the table is not the network's number, a person decides. Never tell the readers the table: they would
copy it, its errors too. A table used here can no longer measure the result.

**The person.** `astra review lane-page <request.json> --json` with `audit_file` (`lane-audit.json`), `photos_dir` (the output of step 1), a new `output_dir` and
optional `links` (`[{"label": "...", "url": "https://...{lat}...{lon}...{heading}"}]`, also `{back_lat}`, `{back_lon}`, 10 m before the stop line) and `limit`. Open
`index.html` in a browser: the person counts first, then sees the numbers of network, readers and table, and decides. "Save the answers" writes
`person.json`, the `person_file` of the next audit; it also says which links were opened. Before you link a map service, read whether its terms allow such use;
do not copy its pictures.

Two readers of the same model make the same mistakes. Never skip the check, and never let the reader judge his own result: measure it with something he
has not seen, a city's lane table or a person who counts a sample without knowing the answers.

## 4. Build again

Give the build of step 0 the key `lane_evidence_file` (`lane-evidence.json` of the last audit) and a new `output_dir`. The lanes go into ASTRA's own copy of
the map, where each one begins, and every rule of the build works on them. `build.filter_stats.lane_evidence` names each approach: stated, already
right on the map (then the build itself changed it: report that as a fault), or without a way. Compare both networks with `astra network compare`.

Report how many approaches were read, corrected and left open, and keep photos, readings and checks beside the network: each correction can be
taken back by deleting its row. A photo shows paint on one day; it says nothing of lights, rules or traffic.
