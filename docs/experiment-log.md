# Experiment Log

What went wrong, what was tried, what settled it. Newest first. One short entry per problem: the symptom, the
cause, the fix or the reason there is none yet, and the number that decided it. Add an entry when an experiment
changes what the next person should do; leave routine runs out.

Which tests a change has to pass, and in which order: [How a change is tested](testing-method.md). The short course of the
project: [Project history](project-history.md).

How the numbers here were measured:

- **Exam**: 16 published SUMO networks that people cleaned by hand, each rebuilt by ASTRA from the OSM extract of its
  date and compared with the human network.
- **Same trips**: the human network's random trips (15 vehicles per passenger lane-km, departing over 30 minutes,
  90 minutes simulated) moved by position onto the other network. Compare networks only this way: trips scaled to
  each network's own size are not comparable, because the human networks cover less area.
- **Seeds**: on congested cases one seed can gridlock and another not. Bad Hersfeld ran 99.9 %, 94.5 % and 76.2 %
  arrived on three seeds of one network. Use ten seeds before reading a difference of a few points.

## Open

### 2027-01-02 The network for cars was in pieces, its junctions in parts, and there was no room before the lights

- Symptom: pictures of Hamburg's junctions showed roads of a few metres, junctions with several lights and roads on top of each other, in
  parts worse than a plain import. Car lanes at lights with room for fewer than two cars on main roads: 191 in the old Hamburg box,
  91 in Zurich, 100 in Ingolstadt (plain import 98, 36, 53).
- Cause: the layer for cars is cut from a master in which every foot crossing, cycle lane and tag divides the road, and nothing put the
  pieces together again. netconvert then draws each junction by the widths of its roads and cuts the roads back by up to 86 m. Lane
  links were guessed again at every join.
- Now: `core/car_network`, one file per kind of fault, each place accepted or left as it was by itself. Before, plain import and now, for
  Hamburg / Zurich / Ingolstadt:

  | | before | plain import | now |
  |---|---|---|---|
  | car lanes at lights with less than 15 m of room, main roads (two cars with their gaps; now 13 m at all three) | 191 / 91 / 100 | 98 / 36 / 53 | 2 / 0 / 1 |
  | car roads under 10 m (about 110 of Ingolstadt's lie in roundabouts) | 1,542 / 1,809 / 1,530 | 403 / 420 / 547 | 31 / 40 / 209 |
  | ground shared by two roads beside each other, m2 | 2,164 / 1,136 / 2,692 | 5,154 / 2,466 / 1,357 | 0 / 0 / 1 |
  | places where two crossing streams have green together and neither yields | 5 / 2 / 4 | 3 / 0 / 1 | 0 / 0 / 0 |
  | car lanes that lead nowhere | 29 / 20 / 27 | 76 / 77 / 63 | 1 / 1 / 1 |
  | stop lines within 3 m of the city's own, Hamburg, % | 40 | 10 | 82 |
  | approaches that lead where the city's lane table says, Hamburg, % | 46.3 | 48.9 | 61.2 |
  | same cars on both networks, seconds per trip | 328 / 301 / 579 | | 310 / 296 / 573 |

- What settled the rules: 96 junctions of Hamburg looked at one by one against the photo and the city's lane table, the network of
  Ingolstadt that people made by hand, 18 further areas counted blind by another session, and one board of about 50 figures that
  every rule had to pass together with all others.
- A join must carry over what a car could do on the short pieces: change lanes. Lanes parted by a bus lane each need their own links,
  otherwise cars stand before the junction for good. A way over two interlocked places is no turning round; a loop round a block is none either.
- netconvert knows a conflict by the order of the roads round a junction, not by the ways it draws. In a joined junction two ways can cross
  that it takes for clear of each other. No count of the board saw it; a reader of the code and a check of drawn ways against the
  right-of-way table did. `<prohibition>` in the net file is the cure, and netconvert keeps it.
- A car that turns left waits inside the junction, and in a wide joined one often on the way of the cars it lets go first: they drive into
  it. Moving these places back (`contPos` of a link), clear also of cars that leave by a road beside them, took the collisions of the same cars from
  23 to 4 in 24 runs over three cities; on the network before all these rules there were 9. When the lights are planned anew netconvert adds such
  places: the step has to run once more then.
- `junctionsEndpointShape="true"` in the net file is the tool for stop lines: netconvert then ends a road where its line ends, in this and
  every later run. At one node all roads need an end of their own or none, and a node that one road only passes needs a shape.
- A road made one over the end of a bridge needs every level at its place (param `levels`). With the level of the bridge over its whole
  length it seemed to lie on another bridge that crosses its part on the ground.
- Tried and dropped: a width limit over the outline of a junction (would cut ten right junctions in Hamburg to stop one or two wrong ones in
  18 areas); 20 m instead of 15 m between two lights by length alone; lane counts from the number of arrows (wrong at 10 of 14).
- The map's limit: of 168 approaches of Hamburg that differed from the city's table, 47 differ because `lanes` in OSM differs from it.
- Not shown: that a city runs better with it. Same cars on both networks: about as fast, nobody left standing.

### 2027-01-02 Cars drove through bollards, into private roads, and into street ends without a way out

- Symptom: two counts of the networks against the map. Bollards and closed gates were open in 5 streets of Hamburg, 13 of Zurich and 13 of
  Ingolstadt; 7.5 km of private and farm roads in Ingolstadt and 2.3 km in Zurich carried everybody; cars drove into 13 street ends and never
  came out; roads tagged `CH:urban` had 80 km/h, 4.3 km of Ingolstadt's main roads twice their lanes, and a street with `lanes=0` was missing.
- Cause: netconvert reads neither barriers nor these words, and ASTRA closed roads after the import. By then netconvert has decided where cars may
  turn back. Now all of it stands in ASTRA's copy of the extract before netconvert reads it. `vehicle:lanes:forward=no` is the one tag it
  reads for a direction, and it lets cars turn back in front of it by itself. After the import all these counts are 0, but for two bollards
  (next but one). Zurich's network for cars has 3.7 of 284.4 km of lanes less, and no other way from road to road is gone.
- A bollard closes 20 m of street, twice the reach of a junction join, so that no join takes its two sides for one place.
- Two bollards without an access tag stand in a one-way street of Zurich where cars park. Nobody could leave it in front of them, so what their
  kind implies cannot be meant: they stay open. With a ban in so many words such a street is closed from crossing to crossing.
- On 21 more maps the same rule closed too much: streets that leave the box (a dead end only because the extract ends there), and 777 m behind a
  secondary road that runs into a piece for buses. And roads with `access=no` and `motor_vehicle=yes` were missing: netconvert reads the first alone.
- The lanes of a two-way main road without a number: one each way on the photo at 11 of 12. The next piece that has a number is a worse
  witness (the lanes of an approach), and so is the hand-made network of Ingolstadt: it still has the two that netconvert guesses.

### 2027-01-02 Joining nodes at import took ways from cars

- Symptom: in 18 areas three ways of cars were gone after the import, and on one road the cars on one side of a bus lane stood for
  good. No count saw it: from road to road the way was still there, for bicycles.
- Cause: netconvert guesses the links of a joined junction anew. A cycle lane takes the only lane of the street ahead and the car lanes
  get none. And beside a restriction with an exception (`except=bicycle`) a road keeps the links of its first node only: after the
  join all its ways over the pieces behind that node are gone.
- Fix: the guard of the join round compares before and after for each group of car lanes (`split_junctions.lost_ways`), and the last
  compile states the links that led there. In Hamburg, Zurich and Ingolstadt 7 of 4,313 joins lose a way; the other rules of the last
  compile had already mended all of them, so these networks stay as they are.
- Tried and dropped: taking such a join back and leaving it to `car_network/places.py`. At two of six places it was not made again: the
  network for cars had three junctions and two in place of one, and at one of them a way was missing. And a link for each side of a
  cycle lane whatever cars can choose: at Zurich's Hohlstrasse it led three times across the cycle lane of an approach that was right.
- On the way: the links of netconvert do not prove that the map allows a way. Beside a restriction with an exception it can leave a lane
  open to cars, and it does not read restrictions over ways (131 of them in Ingolstadt).
- Later the same day: a way back is not always an accident. At Zurich's Utoquai the two lanes for the turn to the left run over a link road
  that leads back to the other carriageway; the import had left it out as a turning round, and the lanes led nowhere. A link road that serves
  nothing else now keeps its way (one join in Hamburg, two in Zurich, one in Ingolstadt), and so does an arrow for turning round. Link roads
  that others use, too, do not: of 35 turnings back at lights that Hamburg's own table can judge one exists.

### 2027-01-02 Cars waited where a road parts, not at their stop lines

- Symptom: at Budapester Strasse in Hamburg the cars of an approach stood 41 m before their stop line, at about 20 more approaches of
  Hamburg, Zurich and Ingolstadt 12 to 42 m before it. These metres were missing for the queue. And where a lane began just before the
  light, the stop line had a lane less than the map and the city.
- Cause: the map draws an approach as one way up to the place where its lanes part, and every branch has its own stop line behind it. For the
  shape of a junction netconvert cuts the roads so far back that less than 7.5 m are left behind this place, and the import takes it for a
  part of the junction.
- Fix: `split_junctions.leave_forks_out` takes such a place out of the join, at 11 joins in Hamburg, 5 in Zurich and 4 in Ingolstadt. On small pieces
  of the map through the whole chain, 13 places with 17 stop lines: 12 now stand where the map has the light and three 5 or 6 m before it,
  where they stood up to 67 m before it or 9 m behind it. Five approaches have the lane that was missing. The import loses no way, no junction
  has a light more.
- Tried and dropped: to take out every such place. Two branches are two approaches, and netconvert gives each a stage of its own: a program
  of 90 s became one of 196 s, and the guard then dropped the whole join. Such a place goes back into the join. And to leave the light of
  lanes that pass beside a junction to itself: Budapester Strasse then had a third light.
- Open: at Budapester Strasse `car_network/places.py` joins the place again, and the cars still wait 9 and 32 m before their lights there:
  netconvert draws one branch to begin 12 m behind the place where the road parts, and from there to its stop line it is 5 m. On the map it
  is 18 m.

### 2027-01-02 Cars waited at red on slip roads that have no light

- Symptom: a count of roads that the joins take in named slip roads round a corner. Of 69 in Hamburg, Zurich and Ingolstadt that leave before the stop
  line and have no light, 27 were gone or ended at the junction's light. 16 of these come into an exit; the others are turns to the left across the
  other carriageway or ways to turn round, and belong to the junction.
- Cause: netconvert cuts the short pieces at both ends of a slip road to less than 7.5 m, and the import takes them for parts of the junction.
- Fix: `split_junctions.leave_forks_out` takes both ends out of the join. On pieces of the map through the whole chain the slip roads are roads of 19 to
  50 m, their cars give way at the end or have a lane of their own, no junction has a light more and no way of cars is gone.
- The first list was wrong: 16 of its 18 slip roads "without a light" begin behind a stop line, so their cars have waited already. Look on the road
  before (nothing stands 20 to 40 m before such a place), and at the photo.
- To take out only the place where it leaves does not help: the slip road then ends at the junction's light with a stage of its own.
- At 9 of 37 such ends the slip road had the right of way against the cars that leave the junction: netconvert lets the road go first that bends less.
- A lane that the map draws as a way of its own looks the same in the data. The ground between it and the way round the corner tells them apart: 3.2 m and
  more at 49 of 50 slip roads, none at such a lane.
- Open: where the exit has less than 15 m (10 m in a street with both directions) up to the slip road the cars still wait for the light: three places.

### 2027-01-02 Two lanes ran into one behind the light, and crossings locked for good

- Symptom: in a test with full roads the cars of two lanes ran into each other inside eight junctions, 150 times. And by a reader of the code: at
  20 junctions without a light in Ingolstadt and 3 in Zurich all cars stood for good after some minutes of traffic.
- Cause of the first: behind a light the map has the number of lanes of the street further on, and two lanes of an approach lead into one
  (14 / 10 / 12 exits of Hamburg / Zurich / Ingolstadt). Now an exit begins with the lanes of the approach (`car_network/exits.py`).
- More lanes alone were no cure. In a `zipper` of SUMO the cars make room for each other from 100 m before it on, and that is before the stop line:
  8.8 cars through 20 s of green instead of 8.0, and 19.9 with two lanes all along. With `visibility` 20 m on its links 16.1, but then 1 car in 10
  brakes harder than 4.5 m/s2, up to 8.6. From as far as a car needs to stop there, 40 m at 50 km/h, it is 14.8 and 1 car in 100. A test in a steady
  flow does not show this: there from 100 m on nearly as many get through (1,598 against 1,716 an hour). At the eight exits 8 % more cars an hour
  when all roads into them are full, 21 % when one is, and 1 collision (with 20 m; with 40 m two of them gave the same within 2 %). An exit that ends
  at a second light or gets narrower within 50 m stays: 4 to 9 % fewer cars got through at three such places. The mean of a whole city does not show
  any of it.
- Cause of the second: where the main road bends netconvert writes a ring into the right-of-way table. The left turn from the main road waits for the
  car that goes straight on from the south, that one for the one from the east, and that one for the first. A plain crossing with 1,760 cars an
  hour came to a stand in five of five runs, 100 cars in it and 405 to 476 before it; with one order for the three (`prohibition`) all 532 to 592 got
  through. A plain import has 11 such junctions in Ingolstadt and one in Zurich.
- A light is lost where all its links are written anew: netconvert writes `tl="dummy"`, and neither it nor SUMO reads the file again. Told once more
  that these links have a light (`uncontrolled="false"`, `--tls.set`), it makes a program.

### 2027-01-01 Lanes lost turns they are painted for, and roads closed to cars stayed open

- Symptom: a lane painted for two turns kept one at 23 of 80 such lanes of the Hamburg build and 13 of 61 in Zurich. At
  the south end of Zurich's Milchbuck tunnel two lanes turn left and the network had one: about 1,150 cars an hour in it.
  Streets with `motorcar=no` (Bahnhofstrasse, Hardgutstrasse) and bans for one direction were open to cars.
- Cause of the lanes: painted arrows counted only beside a lane that leads nowhere. At none of these lanes was there one.
- Cause of the roads: netconvert reads `access` alone, and the correction started only at `vehicle=no` or
  `motor_vehicle=no`. A condition (`delivery @ ...`) on a ban for one direction left it undecided, so the road stayed open.
- Now: 3 of 80 and 1 of 61 lanes. Two of the four lead into a road that another one feeds at a junction without a light;
  there a new connection would make both merge blindly, so the rule leaves them. Against Hamburg's own lane table, 18 of 226
  approaches changed: 9 became right, none became wrong, 9 differ before and after, mostly by a turn back. On 24 photos 13
  show the new turns and none speaks against them; on most of the others the arrows cannot be read.
- A list of lanes or a condition for the other direction (`access:lanes:backward`) had kept four pieces of Gaensemarkt open
  after the first repair; it now says nothing about this direction. Bans by hour go into a closing file for the modelled hours (`scenario_window`); most of
  Zurich's hold at night, and closing them in the network would shut a whole quarter by day.
- netconvert's `--osm.turn-lanes` alone mends less (17 to 10 lanes and 9 to 3 on a plain import).
- Not touched: one controller built as several lights, and green times. That a city runs better with these lanes is not shown.

### 2026-12-25 Lights with one car stage stop the cars for nobody

- Symptom: lights planned with 82 to 91 % green drove 40 to 67 % and stopped the cars 130 to 280 times an hour.
- Cause: netconvert writes 82 s of green as an actuated stage of 5 to 50 s, and SUMO ends it at the first gap of 3 s
  and always serves the red. An empty road has a cycle of 13 s. The form that rests in green (`next="0 1"`) needs a
  crossing in the network, and cutting out the car network drops it. In nine cities 640 lights have one car stage; 22
  of them rest.
- `one_stage_lights_keep_cycle` (off by default) runs the planned seconds. It mends the stops. It gives room only where
  these lights are the narrowest place: four in a row with more cars than fit pass 6.4 to 8.1 % more cars than as
  built, and about the same number when an ordinary light follows (test road, three seeds). In Hamburg 53 such lights
  with a fixed program (91 % green) let no more cars arrive that we can see from 8 to 9 h (+1.6 points, three seeds,
  mark 2) and fewer from 7 to 8 h, cause unknown.
- "One car stage" is not "much green". In 167 of the 640 lights the other stages belonged to streams cut out of the car
  network, and the plan gives the cars 17 to 52 %, most 47 %. Fixed there, all 12 lights in Hanover that
  could be tried alone passed 38 to 59 % fewer cars. The option leaves a light as built when its plan gives less green than the built light can.
- A twin that plans every program again (`supply.unserved_phases` `replan`) keeps the changed lights fixed: 34 in
  Hanover and 13 in Bad Hersfeld came back as static programs, 41 of them with 82, 3 and 5 s. The option does not cause
  the planning: 56 and 7 programs call for it with and without the option.

### 2026-12-23 Main roads that cars could not leave, and an exam that did not show it

- Symptom: all three seeds of Zurich's morning stood still. Seven of the ten approaches that stalled first queued behind one place
  where both ways on left from the right lane and the left lane led nowhere. 33 roads of class tertiary and above had no way through for
  cars, 3 in the Hamburg box, and 1 to 26 in nine of the 16 exam networks.
- Causes: the lane rules ran before the forbidden turns were taken out; a lane closed to cars held all ways on of a road; netconvert
  drops the ways on beside some restrictions with `except`; a junction join swallowed an 8 m piece of road beyond the box; netconvert reads
  `oneway:bus=no` on a two-way road as one direction for buses only. Each has a rule and a test now.
- The exam said "no harm" all the time, because random trips are routed around such a road. A comparison of the ways before and after a
  change did not show it either where the fault was in the first import. What found it was a list of main roads without a way in or out,
  which needs no other network: `plain_finish.drivable.roads_without_a_way_through` in every build report.
- The number can also reward a fault. Luxembourg had 1,948 teleports with the lane rules and 2,558 (+610 +- 126, ten seeds) once a
  main road that OSM shows open was open: 600 of 20,167 random trips took it as a short cut. Its only other way on had been a cobbled
  living street. Whether cars may take a turn is decided by the map (arrows, the same street going on), not by the teleports. Against the
  build before all lane rules (2,369) there is no clear difference.

### 2026-12-23 The random ways of the candidate routes were not random

- Symptom: a pool of routes held one way for each pair of ends, however often the pair was drawn.
- Cause: duarouter 1.27.1 uses its random factor or its preference for main roads, not both, and says nothing. With
  `--weights.priority-factor 5` the ways are the same with `--weights.random-factor 2` and without it (1,401 of 1,401 in Hamburg; found a second
  time on 400 trips). ASTRA has given both since 13 December (bd9ed1b0).
- Rule: the preference is given as edge times (`--weight-files`), and the random factor works beside it. Without the random factor the edge times
  give the ways of duarouter's own option for 1,397 of 1,401 trips between 400 drawn edges on one Hamburg network, and for 230 of 250 between
  random ends on another; the rest are nearly equal ways (17 of the 20 within 2 % of the cost, one 14 % apart). With it about one trip in eight or
  nine gets another way, on both.
- What it touches: every fit by calibrators or whole trips from 13 to 23 December 2026, in Hamburg, Zurich, Paris and Madrid, here, in the README and
  in `docs/hamburg-twin.md`. Seeds differed in the ends of the trips and in the simulation, not in the way between two ends. The numbers stand as
  measured. What more ways change in them nobody has measured.

### 2026-12-23 A count at a junction arm stood on the crossing road, or in the tunnel below

- Symptom: a fitted demand sent 11,000 vehicles a day where the city had counted 4,000 to 6,000, and Budapester Strasse had 5,700 in the table
  of road volumes where our own station counted 14,515.
- Cause: Hamburg marks each arm of a junction 24 m from its middle, on one of eight sides. That is a label, not a place on the road. The
  table gave the count to the nearest road: for 41 of 270 arms one that belongs to another arm or lies inside the junction.
- Second fault: at Steintorwall the city's map has one number for the surface road and the Wallringtunnel together, and each got all of it; the
  counts of the surface road stood in the tunnel.
- Rule: the junction table names the junction and its middle, and a count goes to the nearest road that leaves the junction on this arm and on no
  other. An arm without such a road gives no volume (34 of the 270). One volume for a tunnel and the road above goes to neither.
- Decided by our own stations: one of 35, Budapester Strasse, gets another value, and with it alone the error of the junction counts falls from 19.6
  to 17.7 % a day. All changed arms were looked at by street name and by where their road leads; one small one stays doubtful.
- Still wrong: Domstrasse 45729831#2 gets the 27,350 of Willy-Brandt-Strasse, because it leaves close to the counted arm and its own arm is not in the
  table. Only the comparison with the map drops it.
- Not found by this: a count that is right in place but old. Dammtorstrasse has 14,000 on the map of 2019 and 8,600 and 8,800 counted in 2023 and 2024.

### 2026-12-22 A road that goes straight on through a large junction is no U-turn

- Symptom: a main road of Hamburg with 19,028 vehicles a day had no candidate route to the border. The filter for routes that turn
  back dropped every route with two edges in a row between the same two junctions. Between the parts of a large junction a road
  can go straight on that way (1 degree there).
- Seed 1: Hamburg lost 100 of 29,561 good routes, Paris 10,281 of 28,148, most of them on its large roads (a quay had 365 candidates
  instead of 5,619). Madrid drops 0.3 % in all, so it is not concerned. Now a turn back is one of more than 150 degrees.
- Every simulation of Paris before this entry was made with the fault, also the figures of Paris in the README. Whether the fix
  changes the volumes or the jam there is not settled here.

### 2026-12-22 Station error of the calibrated twin below 1: a fit residual, and nothing better between the stations

- Symptom: with calibrators on all 39 stations of the big Hamburg box the station MAE stayed at 2.2 vehicles per
  15 minutes, 1.3 after every fitted onward route was kept per calibrator. One station, `hh_6694941`, was 0.30 of it.
- Cause at that station: its loop lies 0.1 m behind the start of the lane. SUMO puts an inserted vehicle's back 0.1 m
  inside the lane, so the loop missed them: 14 % of the station's day. In a test edge it saw 42 of 60.
- Cause elsewhere: queues at the next signal reach back to the counted edge and the calibrator finds its start occupied.
- What stays: every inserted vehicle now starts with its back before the lane (default), and a car can be fitted to cited
  queue spacing and discharge headway (`astra twin vehicle-type`: 6.8 m, 1.84 s; SUMO's default car 7.5 m, 1.94 s).
  Commit 7aa912a3, network of 21 December, seeds 1 to 5, mean and range, 227 lane fields held out. There the start
  position came only with the car file, so the two are NOT separated:

  | day, variant | station MAE | without `hh_6694941` | held-out MAE | held-out bias |
  |---|---|---|---|---|
  | 1 Dec, default car, SUMO's start position | 1.32 (1.21 to 1.38) | 1.02 | 27.2 | -47.2 % |
  | 1 Dec, fitted car and new start position | 0.68 (0.62 to 0.80) | 0.68 | 27.3 | -47.1 % |
  | 8 Dec, default car, SUMO's start position | 1.49 (1.32 to 1.59) | 1.14 | 27.4 | -47.2 % |

  The only run that changed the position alone (one seed, 60 routes per calibrator, before #63) went from 2.13 to 1.62.
- What it is not: every station is enforced, so this is the residual of the fit. At the 56 independent sections the
  hourly flow error is 61.0 and 60.9 %, another real day 9.7 %, a guess per road class without simulation 51.9 %. 47 % of
  the counted vehicles start on a station's edge. `hh_0296982`, about 1,050 vehicles a day, got under 95 % of its
  daily count in three of five seeds.
- Tried and not kept: planned first turns after a counted edge (`passage_policy`). With the car it gave 0.65 and 0.64, no
  gain at the stations or between them. It cut teleports from 138 to 18, mostly around one signal of that network that
  gave two crossing movements green at once, and it counted bus lanes as turn lanes.
- Not kept either: starting part of the count of quiet stations by schedule (it creates 10,462 vehicles a day at three
  stations that the calibrators' own `inserted` leaves out: count vehicles started on a station's edge by any means),
  and a car of 6.3 m and 1.72 s; no photo or measured headway supports it.

### 2026-12-22 More counted roads make the guess better; the whole-trips twin does not gain from them

- Hamburg big box, 1 Dec 2026, `whole_trips` with the default route fit, five seeds. The 56 lane-field sections left out in three
  folds, those of the other two folds added to the 39 stations as input (76 or 77 inputs), against the runs that hold all 56 out:

  | hourly WAPE at the 56 sections | 39 inputs | 76 or 77 inputs | difference | by fold |
  |---|---|---|---|---|
  | twin | 39.0 % (37.9 to 40.2) | 44.0 % (41.7 to 45.3) | +5.0 | +10.3, +12.2, -4.4 |
  | mean of the counted sections of the road class | 55.6 % | 38.3 % | -17.3 | -17.9, -18.4, -15.9 |

- Solid: the guess gains in all three folds, the twin shows no gain. Not shown: that more inputs harm the twin. They were added in
  three ways only, and the three do not agree. The interval over places (+0.7 to +10.4) holds these three splits fixed.
- With 39 inputs the twin beats the guess (-16.6, -33.3 to -2.0), with 76 that is no longer shown (+5.7, -5.2 to +16.5).
- It is the route fit, not the simulation: the fitted routes alone go from 37.9 to 42.7 % and from 38.8 to 42.0 % (seeds 1 and 2),
  and leave 4,400 to 7,500 counted crossings unmet against 121 before. 7 of the 15 runs with more inputs end in gridlock, none of
  the five others; the eight without it show the same (43.2 against 38.4 %).
- So where a city counts many roads, use the road volume table. Tried with the default fit only.

### 2026-12-22 One count on several sections is evidence once

- Symptom: 165 usable left-out sections in Paris carry the counts of only 74 counters: the city writes one station's count on
  neighbouring arcs. 49 of these counts stand at more than one junction, so an interval that resamples junctions is too narrow.
- Rule: sections of one junction or of one counter are drawn together (`independent_groups`), the report names the number of
  counters, and the folds of a rotation keep the sections of one counter together (4 of 78 counts were split before; no
  score was touched, because a section that repeats an input's count is left out).
- What moved: the intervals. For one route fit in Paris 36.7 to 46.4 became 34.3 to 49.6 (error 41.1 %). The Paris row of
  whole trips below is corrected, 69.6 to 93.0 before; it also named 165 sections and rests on 158, those counted on the other
  day too. Hamburg: 39 sections, 39 counters, unchanged. The ranges of road volumes moved by 0.01.

### 2026-12-22 A two-way volume belongs to the road, not to the piece of it

- Symptom: 43145614#1 in Hamburg got 110,000 vehicles a day on two lanes. The city's map and junction counts give both directions
  together, and the table halved them only where an opposite edge ran beside the very piece. Where that side is cut off at the
  border or lies far off, one direction got all: 88 of 1,648 edges of the map.
- Second fault: a count spread along the road also into a main road that a side street can only join. 5,000 stood on
  Stresemannstrasse where 18,850 were measured. The counts of the day were spread the same way.
- Rule: a road is shared when at least half of it, 600 m each way, has an opposite side; a street without any keeps the whole
  volume; where only a farther road runs the other way, or more than 20,000 a day fall on a lane, there is no volume and the
  row says why (20 edges). A volume is passed on only between edges that carry the same traffic.
- Decided by our own stations, per direction: the map is off by 17.2 % a day against 21.9 % before, the junction counts by 19.6 %
  against 22.1 %. For both directions together they are off by 10.1 and 12.1 %: the rest is that no road has two equal halves. The ranges
  below were measured on two-way totals and are now per direction, as the table states its volumes; so they are wider.

### 2026-12-22 The volume of a road without a counter: from a table, not from the simulation

- Routes that carry the counts leave the other roads to the routes that happened to be drawn. At 70 junction counts in Hamburg
  away from every station the default fit is off by 58 % a day, the mean of the counted sections of the road class by 27 %. A
  fit with lane limits and that mean as a weak target got to 36 % (one seed) and missed the stations it was given by 18 %
  an hour when every vehicle drives its whole trip.
- What each source is worth, true daily volume over its value, 10th to 90th percentile, ordinary Tuesdays of 2026:

  | source | range | from |
  |---|---|---|
  | counted one or two weeks apart | 0.94 to 1.13 | 39 counters Hamburg, 35 Paris |
  | same place, 1 to 3 years older, half of the two-way volume | 0.73 to 1.25 | 102 values of Hamburg's gauges |
  | same place, 4 to 7 years older, half of the two-way volume | 0.68 to 1.40 | 144 |
  | Hamburg's model map of 2019 | 0.46 to 1.38 | wider side of 33 stations and 59 junctions |
  | mean of the road class | 0.52 to 1.60 | 72 left-out counters in both cities, 70 junctions |

- First day with it (Hamburg big box, 39 stations, calibrators, one seed): 31 of 39 counted sections are inside their range, but
  of the roads with an older count only an eighth, nearly all others below. A calibrator puts its vehicles on at the counter, so even
  the same road before the counter can carry less than half. 112 of 183 km, the small roads, have no source at all.
- So `road-volumes.csv` names the best source per road and marks where the simulation leaves its range (`RANGES` in
  `core/road_volumes.py`). The map was probably made with the stations' counts, and at the junctions it was no closer than
  the road class (30 against 27 %). The ranges are Hamburg's and Paris's; another city can differ.
- 23 Dec: a junction count goes to the nearest road, which can be another arm: a main road got the 650 vehicles a day of a side street where the
  city's map has 32,000. Now, where the ranges of two tables have no value in common, neither is used: 72 of 1,060 road pieces in
  Hamburg that have both. Real changes since the map of 2019 are lost with them. The figures above were made before this.

### 2026-12-22 Lane counts: neither the photo nor the city's table is the truth alone

- First test, 80 approaches in Hamburg: where two readers of an aerial photo (0.2 m) agreed and were sure, and differed from
  the network, they were right 14 of 14 times by the city's table. The rule was chosen after seeing the results.
- Second test, the rule fixed beforehand, 238 other approaches: 15 changes, 8 repaired, 6 spoilt, 1 still wrong. Not used.
- The city's lane table was the yardstick, and it is not clean: it counts tagged bus lanes as car lanes at 4 approaches and
  leaves them out at 7. Against further registers, where the table stands alone against network and photo it is right in 4 of 9
  strong verdicts; where table and photo agree against the network, at least one city register confirms them in 19 of 22 cases, both
  registers together in 6 of 6.
- So: two sources that agree make a proposal for a person; one source alone changes nothing.

### 2026-12-22 A new city by the documentation: Madrid builds, but no day finishes

- An agent that knew the project but kept to the skills, `astra --help` and the documentation: 15 `astra` calls, none invalid, 7
  completed (2 failed at the map server, 2 ended at the time limit, 4 were stopped by the session itself), 5 manual steps, no hand edit of
  the network, 129 of 135 counting points bound. There is no reader for Madrid; the format description was enough to write one.
- Every run of a day jams in the morning, with calibrators and with whole trips; the one finished morning is 83 % off at
  sections left out (one seed, one fold), a guess 36 or 60 %.
- ASTRA did not say so while it ran, and at its time limit it did not name the limit. Since #80 it does both.
- The jam: gridlock from 08:15; the first standing queue at a counted road at 07:15 (Raimundo Fernández Villaverde). Rerouting every
  60 s does not help (8,482 teleports by 10:47 against 7,127).
- Not the cause: the bursts in which calibrators insert, late in each count interval. At night the whole network swings between 0
  and 340 to 500 vehicles within a quarter hour. The 15-minute counts cut into 5-minute pieces halve that and end the teleports of the night (19 to 0
  by 06:00), but the first queue stays at 07:15 and half of the vehicles stand from 08:00 either way (one seed, same routes).
- Look at the routes first: most of the flow at the 25 left-out sections is missing before any queue. The fitted routes hold 63 %
  of the count, 28 % is left once a vehicle starts at its first counted section, 22 % arrives in the simulation.

### 2026-12-22 A fit that has not converged has one more setting: its number of steps

- A new fit of route flows gave 29.1 % at left-out Hamburg stations after 400 steps and 30.6 % after 300; two Paris folds gave
  44.8 to 49.2 % between 100 and 3,000 steps. Written as a convex problem it gives 31.1 % in Hamburg (guess 44.5) and 41.1 % in Paris
  (guess 40.1), seed 1; its two weights were chosen on the same folds. At 70 Hamburg junction counts it is worse than the guess: 36.3
  against 26.6 % (difference +3.1 to +17.5).
- A modelled volume map seemed to bring 25.6 %. Without the map's values on the left-out corridors, and converged, it brings
  nothing (33.1 against 31.1 %, interval of the difference -1.1 to +6.7, one seed): such maps are made from the same counters.
- Volumes of the fitted routes, no simulation. The fit is not in the product.

### 2026-12-22 Masked command output still shows a strong model which city it is

- With names, ids, paths and coordinates masked (`ASTRA_MASK_DIR`), fresh readers without tools named Paris first in 9 of
  16 readings and Hamburg first in 3 of 16. They used the structure of the data, not a leaked name. Place names removed
  and detector figures rounded made no clear difference (four readings per model, city and version: too few for a small one).
- By daily total and peak hour, 44 of 52 Hamburg stations are still found in the published count table (49 without rounding).
- Do not call it privacy or anonymisation, and do not add rule after rule to it: data that must stay in the house needs
  a model that runs there. Numbers and method: [Output masking](mcp-tool-catalog.md#output-masking).

### 2026-12-22 Whole trips in the mesoscopic model: closer than a guess in one of three tests

- Of the counted flow at 56 independent sections the calibrated twin carries 42 to 44 %, because a vehicle starts at
  its first counted section. The fitted routes hold more: 69 % as fitted so far, 96 % when the fit does not first prefer
  routes over several counters (one step; error of the route volumes at stations left out in turn 46 % against 56 %).
- `fit_method: whole_trips` fits in one step and drives every vehicle from start to end in SUMO's mesoscopic model with
  limited junction control, no calibrators. Hamburg big box, OSM only with the lane rules, 39 stations as input, seeds
  1 to 5, hourly flow, made before zero runs were read as unknown:

  | | WAPE | bias | closeness index against the guess per road class |
  |---|---|---|---|
  | 1 Dec 2026 | 39.0 % (37.9 to 40.2) | -4.2 % | 0.36 (0.06 to 0.55) |
  | 8 Dec 2026, nothing changed | 38.9 % (37.9 to 40.0) | -3.1 % | 0.37 (0.10 to 0.56) |
  | guess per road class, 1 and 8 Dec | 55.6 and 56.4 % | | 0 |
  | calibrated twin, 1 Dec | 63.0 % (62.3 to 64.0) | -57.6 % | -0.16 (-0.68 to 0.19) |

- The lead does not carry over. Stations left out in turn (five folds by corridor, volumes of the fitted routes without a
  simulation, one seed, hourly WAPE):

  | | fitted routes | guess per road class | mean of all counted roads | another real day |
  |---|---|---|---|---|
  | Hamburg, 39 stations, 1 Dec | 45.7 % | 46.9 % | 44.5 % | |
  | Paris, 24 Nov, 158 left-out sections that carry the counts of 72 counters | 80.2 % (64.8 to 101.8) | 39.8 % | | 10.5 % |

  In Paris the closeness index is -2.1 to -0.8, and folds 1 to 3, simulated, stood in gridlock from the morning. A road's
  volume follows the number of drawn candidate routes that cross it: a one-lane residential street gets 54,035 vehicles
  a day against 2,947 counted, the quays about 3,000 against more than 20,000. So the fit needs volumes from data, or a
  guess, on the roads without a counter, and a limit per lane.
- Vehicles that wait to enter do not show among the standing ones. The gridlock check now also counts a quarter hour in
  which more wait than drive; it finds the three Paris runs and none of 282 Hamburg runs.
- It is volumes only. The routes alone, not simulated, give 38.9 %: the simulation adds nothing to them. Junctions act
  only where a vehicle wants to enter a jammed queue, so at most 3 % of the vehicles stand. With full junction control
  the same trips lock (62,953 teleports by 13:30, one seed).
- The microscopic model does not carry whole trips through the morning. Tried on one seed each, gridlock from: OSM only
  07:45; with rerouting 07:45; least green 15 s 07:30; the city's lane connections 08:45, with rerouting 09:00, with
  vehicles that pass a junction blocker 08:30 to 08:45; 87 recorded controllers (8 Dec) 06:45 against 07:45 with built ones.
- On the network with the city's connections no signalised approach is over its capacity before 08:30, so signals are
  not what limits that peak under the demand of the stations.

### 2026-12-22 A detector at zero: failed, or a closed road?

- Symptom: a calibrator told zero removes every vehicle of its road (test road, 100 vehicles in 15 minutes: 96 removed,
  none passed). An unknown interval leaves the road alone (94 passed, none removed). So a failed detector that reports
  zero closes a road in the twin.
- A zero by day is not a failure by itself. On Saturday 12 Dec 2026 up to 12 of 39 Hamburg stations fell to almost
  nothing between 16 and 18 h, one after the other: closed streets. Eight zero runs there stood for 78 to 403 expected
  vehicles. Single vehicles kept coming, and no zeros lasted longer than half an hour.
- Rule: an hour or more of exact zeros where the detector should have counted 20 vehicles or more is unknown
  (`unlikely_zeros`), and listed. 14 days at 39 stations: none. 457 lane fields: 9 runs on 1 Dec, 3 on 8 Dec, among them
  six fields that never counted. What closed or broke them is not known; `zero_counts: trust` keeps them.
- Limit: the expectation uses the daily curve of the other detectors. Each of the 39 stations given a true closure every
  night from 00 to 05 is read as unknown (39 of 39), so such detectors must be named in `zero_counts`. A detector stuck
  except for one vehicle an hour is not found (0 of 39).

### 2026-12-22 The calibrators-off morning jams: find the head of the queue, not the first teleport

- Symptom: with whole routes and no calibrators the big Hamburg box stands from 06:45. The first teleports are south
  of Hauptbahnhof; an earlier note took that place for the defect.
- Five-minute lane data followed downstream along the routes: the queue was there an hour earlier than the
  teleports and its head is 600 m on, where Willy-Brandt-Strasse meets the tunnel exit. netconvert's import had
  crossed the two lanes of the approach (right lane into exit lanes 0, 2, 3, left lane into 1); the left lane passed
  2 to 3 vehicles in five minutes beside 57 to 80. The build now puts such lanes in order (`crossed_lanes` in
  `plain_finish.lane_joins`). It is rare: 2 approaches in the big box, 1 in 11 built exam networks.
- It delays the jam and does not cure it. Vehicles teleported after waiting too long, seeds 1 and 2: 428 and 605
  by 07:00 before, 247 and 438 after; by 07:45 3,309 and 3,594 before, 2,165 and 3,131 after.
- Do not go on repairing that place before the routes are right: the section behind the merge counts 1,683 vehicles
  an hour, the fit sends 1,617 of them over the surface road and 317 through the tunnel, and no counter sees the split.

### 2026-12-22 The cap on onward routes cut the calibrators' traffic off whole approaches

- Symptom: 10 to 13 of 54 independent approaches got no vehicle in a day, on every seed. All of them had candidate
  routes and fitted vehicles.
- Cause, for 38 of the 61 cases over five seeds: a calibrator took only the 60 most used of its fitted onward routes, a
  median of 416, and 57 % of their weight. The other 23 lie before the first counted section of the vehicles that use
  them, where a run with calibrators drives nobody.
- Without the cap, big Hamburg box, OSM only with the lane rules, 1 Dec 2026, 39 stations enforced, seeds 1 to 5:

  | | cap of 60 | no cap |
  |---|---|---|
  | hourly flow error at 56 independent sections (WAPE) | 65.4 % (64.4 to 66.3) | 63.0 % (62.3 to 64.0) |
  | bias there | -58.5 % | -57.6 % |
  | approaches without a vehicle, of 53 | 12.2 (10 to 13) | 4.8 (3 to 7) |
  | stations passed | 96.1 % (95.7 to 96.5) | 97.2 % (96.7 to 97.6) |
  | teleports | 1,597 | 961 |
  | edges on a route | 57 % | 83 % |

- Paired by seed the error falls by 2.4 +- 0.1 points. The twin still misses more than half of the flow there, and the
  guess from the stations' mean per road class (55.6 %) stays closer than the twin.

### 2026-12-22 How close is the twin away from its stations: the four numbers of `astra twin report`

- Before this the manifest led with errors at sections a calibrator holds (5.8 vehicles, 96 % passed) and a skill of
  0.62 to 0.65 at held-out lanes. That skill compared single lanes with whole cross-sections and is withdrawn.
- Hamburg big box, OSM only with the lane rules, 1 Dec 2026, 39 stations enforced, all lane fields held out, seeds 1
  to 5. 56 whole cross-sections are independent; 20 miss a lane, 15 lie on a station's road (upstream or
  downstream), 2 repeat a station's series:

  | hourly flow at the 56 sections | WAPE | bias | GEH < 5 |
  |---|---|---|---|
  | twin | 65.4 % (64.4 to 66.3) | -58.5 % (-59.8 to -56.7) | 27 % |
  | the same sections a week later (8 Dec) | 9.7 % | +2.5 % | 95 % |
  | guess: stations' mean per lane, by road class | 55.6 % | +32.6 % | 36 % |
  | guess: stations' mean per lane, all stations | 75.9 % | +39.9 % | 21 % |

- Which guess is taken decides whether the twin is better or worse than it: the closeness index is -0.21 (-0.77 to
  0.17, junctions resampled) against the first and 0.16 (-0.11 to 0.39) against the second. Neither says that the
  twin beats a guess. Seeds move the error by 2 points, the choice of junctions by 17: more seeds are not more evidence.
- The city's lane connections change little there: with them and the lane rules 64.5 % (64.2 to 64.7), paired difference -0.9 ± 0.3
  points, while the station error falls from 5.8 to 2.2 vehicles (`astra twin report` on the finished runs, 22 December).
- Where the flow is lost, as a share of the counted flow: the fitted routes put 69 % there without a simulation, 47 %
  is left when a vehicle starts at its first counted section (as it does with calibrators), 42 % arrives in the
  simulation. Most of the gap is routes and where vehicles start, not signals or lanes.
- Correcting the network total makes it worse (54 approaches: 63.8 to 77.1 %), correcting each approach's daily total
  brings 29.6 %: the vehicles are on the wrong roads. 10 to 13 of the 54 approaches get no vehicle at all.
- 51.4 % (49.6 to 52.8) of the vehicles at the interior stations drove there; the rest was put there or taken out.
- The gridlock rule is a convention (an hour of standing). Over 230 day runs the longest standing stretch takes every
  length, so read it beside the verdict. A rule on teleports per running vehicle fired in half of the quarter hours
  of runs that did not jam.

### 2026-12-21 Lanes that lead nowhere, end or begin, and split nodes: three rules in the build

- Symptom: on the big Hamburg box one station passed 53 % of its count because, 600 m downstream, a lane led
  nowhere beside a lane that went on (entry of 16 Dec below). Looking for the pattern found three: a car lane
  without a connection beside a lane that goes on into a road with a free lane; one carriageway that goes on with
  fewer or more car lanes, where the ending lane has no connection or the new lane no feeder; a split or merge
  whose junction area is 20 m or longer with edge stubs under a metre (Millerntor: 56 m, edges of 0.2 and 0.6 m).
- The build now states these in the last compile of the master (`core/lane_joins.py`): the dead lane gets the free
  lane next to its neighbour's target, never a turn back into the same road; an ending lane merges into its
  neighbour's lane and the node becomes a zipper where nothing else meets it; a split or merge that nothing else
  meets becomes a band 2 m deep. Hamburg: 10 dead-lane connections (the hand-diagnosed one among them), 55
  lane-count connections at 49 nodes, 18 zipper nodes, 6 thin nodes (Millerntor: 53 and 57 m).
- Stations, 1 Dec, 39 enforced, seeds 1 to 5 of fit and run, mean route 1.7 km, 57 % of the edges on a route.
  Shares are of the 442,842 counted vehicles:

  | network | passed | detector MAE | teleports | collisions | not inserted | inserted | removed |
  |---|---|---|---|---|---|---|---|
  | OSM only, before | 92.6 % (86.1 to 94.9) | 9.8 | 3,374 | 100 | 7.4 % | 46.4 % | 3.1 % |
  | OSM only, with the rules | 96.1 % (95.7 to 96.5) | 5.8 | 1,597 | 135 | 3.9 % | 48.0 % | 3.6 % |
  | + city lane connections, before | 97.1 % (96.2 to 97.8) | 4.4 | 913 | 97 | 2.9 % | 45.7 % | 3.8 % |
  | + city lane connections, with the rules | 99.1 % (99.0 to 99.1) | 2.2 | 123 | 98 | 0.9 % | 46.8 % | 4.1 % |

- What this does and does not show: fewer counted vehicles find their road full (7.4 to 3.9 % and 2.9 to 0.9 %).
  The calibrators still insert about 47 % of the counted vehicles and remove about 4 %; that share does not fall.
  More room and a better network look the same in these columns. Held-out sensors decide. The first such number,
  on the network of the last row with 212 bound lane fields held out: MAE 28.1 at a mean count of 40, flow 49 %
  low, GEH under 5 in 35 % of the intervals. The stations are met; the roads between them are not.
- Exam, 14 cases (Turin left out; TUM Ingolstadt's extract was missing and is running from a new download), ten
  seeds, same seeds per variant, difference to the unchanged build in points of arrived share, mean ± standard
  error. Patches on the built network: nine cases at the ceiling and Monaco within 0.02; Luxembourg +0.3 ± 2.1;
  Bad Hersfeld -2.5 ± 2.5; Brunswick +1.0 ± 1.3; InTAS -1.1 ± 2.1; Dublin DCC +0.1 ± 0.04. Networks built with the
  rules (before the second correction below): ceiling cases and Monaco within 0.01; Luxembourg +0.1 ± 2.0; Bad Hersfeld +1.8 ± 1.1; Brunswick -1.0 ± 1.3;
  InTAS +0.1 ± 1.5; Dublin DCC -0.45 ± 0.20 (99.46 against 99.91 %, worse in 6 of 10 seeds).
- Two flags. The dead-lane patch alone lost 3.4 ± 1.2 points on Brunswick (9 of 10 seeds); that patch still gave
  a second lane the turn back, which the rule no longer does, and with the lane rule beside it the difference is
  +1.0. And the built Dublin DCC lost half a point on a case at the ceiling. The congested cases move by one
  to three points between seeds, so the exam shows no harm beyond that and can show no gain.
- Two corrections on the way, both from reading built networks: the dead-lane rule gave the lane beside a
  turnaround a turnaround of its own (4 of 14 connections in Hamburg), and where two lanes end side by side the
  outer one stayed without a connection. The table is from the code without the first and with the second
  repaired; the earlier builds gave 96.2 % and 99.1 %.
- In the multimodal master the rules are more careful than the experiment on the car layer was: a node that a
  path, a track or another edge meets keeps its type and its shape (18 zipper nodes against 29, 6 thin nodes
  against 16, of which 10 were signalised junctions with paths).

### 2026-12-16 Count fields, one lane each: bound to lanes through the city's lane table

- Hamburg counts 515 fields in the big box, each on one lane, every 5 minutes. A field has a position and no
  direction of travel. The detector mapping bound 230 of them to a whole edge, which a field does not count, and
  left 283 for review.
- The city's lane table (`astra source hamburg-lanes`) has a point and a heading for every lane at its stop line.
  Of the 458 fields at intersections of that table, 388 lie within 2.0 m of a lane point (median 1.0 m) and 26
  between 2 and 5 m; fields on exit lanes lie 11 m away (median).
- `astra calibrate lane-detectors` gives a field the observed lane within 2 m and that lane's place across its
  approach edge: 227 fields on 98 edges, on 79 of them every car lane counted (the stations cover 39 edges). Left
  out and listed: 92 on an approach with another number of car lanes than the city's, 57 at intersections the
  table does not hold, 37 beside the observed lanes (2 to 8 m) and the 31 fields of the edges they lie beside, 28
  further away, 27 between two lanes, 9 on lanes that bind to no edge, 5 nearer to where a movement leaves, 2
  second on a lane.
- Check without a simulation: a station is the sum of fields. 11 stations reach a wholly counted field edge without
  a branch; at 9 the sum of the bound fields equals the station in each of the 96 quarter hours of 1 Dec. Of the
  other two, one is a single field of another edge (sum 1.32 of the station) and one is open (1.03).
- Why a field beside the lanes takes its edge out: station hh_0296911 is the sum of four fields where the lane
  table and the network have three lanes. The fourth lies 6.5 m beside them; the three bound ones gave 94 % of the
  station and would have been fitted as the whole road.
- The check sees the edge, not the order of the lanes on it. The field's `lane_use` does not settle that: SUMO
  calls the lanes of a split carriageway straight where the city says left or right (19 of 133 labelled fields).
- Next: run the twin with the fields as held-out sensors, and read fields on an edge that also carries a fitted
  station (only the split over the lanes is open there) apart from the others.

### 2026-12-16 A queue with no signal short of green: count the lanes that carry through

- Symptom: on the big Hamburg box with the city's lane connections one station passed 53 % of its count (39
  stations 97.1 %). The next signal had capacity for it; the queue stood all day for 480 m through two junctions.
- Cause: 600 m downstream, where a 13 m piece with five car lanes meets one with four, one lane led nowhere and
  the right exit lane had no car feeder. Along a chain of 240 m of short edges only one lane could be driven
  through without a lane change; vehicles sort into it early and cannot change on short, full edges. One lane's
  flow on a road of two to four lanes.
- `stages.lane_continuity` of a calibrated twin now lists such chains per counted edge (lanes of the narrowest
  edge, lanes that carry through, the junction after which the fewest go on). It is a list of places to look, not
  a verdict: of 17 chains on that network most pass their flow, because vehicles do change lane on short edges
  while traffic is light. The one that mattered was the long one with much flow.
- Decided by: one connection added at that node, five seeds, 39 stations: 97.1 % to 99.0 % passed (98.9 to 99.2),
  detector MAE 4.4 to 2.2, the station 53 % to 87 %, and two stations on the next road 84 % and 96.5 % to 100 %.
### 2026-12-21 Intersection 937 edited and on its recorded program

- Question: do the edits at the city's intersection 937 (third picture pair of the README: stubs joined, junction
  area shaped, lane counts, the city's lane connections) change the twin? 8 Dec, 39 stations enforced, seeds 1 to 5,
  paired by seed; ± is the standard error of the paired difference:

  | | ASTRA's build | with the edits and the recorded program | difference |
  |---|---|---|---|
  | Passed | 94.0 % (90.5 to 96.1) | 94.0 % (91.0 to 95.2) | 0.0 ± 1.0 points |
  | Collisions in the day | 99 (52 to 130) | 179 (135 to 219) | +81 ± 20 |

- The second column changes two things together: the edits, and the program the city recorded at the intersection's
  five controllers. Neither the unchanged share nor the extra collisions can be put down to the edits alone. The
  first column also dropped one unserved signal phase at a controller 3.2 km away; the second kept all phases.
- No run has a collision within 100 m of 937. One junction about 370 m away (near lon 9.989 lat 53.547) goes from 22
  to 136 a day (+114 ± 15), partly offset elsewhere; its roads, lane connections and program are the same in both
  networks (checked for seed 1). Cause: two right turns leave from the same lane, `39978006#1` lane 0 (into
  `1419324731` and into `22653469#0`); their paths cross inside the junction and SUMO does not list them as foes.
  With the edits and the recorded program more traffic takes the first turn, an estimated 679 to 1,075 vehicles a
  day against 0 to 173. Why the routes shifted is not known.
- Next: run the edits with the built programs, same phase setting, before saying what the edits do; and look at
  where collisions happen before blaming the place that was edited.

### 2026-12-16 Recorded signals match the counts worse than built, actuated programs

- `astra source hamburg-signals` and `astra network observed-signals` turn what the city's signal groups showed
  into the program of a junction, one state line per interval between two switches, for the whole day. A junction
  takes part only when every signal-controlled car connection finds its group lane by lane, no two links that
  block each other are ever green together, and no two crossing straight-on streams are green together for more
  than two seconds. SUMO checks neither of the last two when it loads a program. Hamburg, 8 Dec 2026, on the
  network with the city's lane connections: 33 of 281 controllers, 143 car links. Left with their programs: 156
  without an observed lane on an approach, 48 with another lane count on an approach, 19 with a connection that
  finds no single group, 17 whose group has no states, 5 and 3 by the two checks.
- 8 Dec 2026, calibrators, seeds 1 to 5 of fit and run, every station enforced; a vehicle drives 1.7 km and 48 %
  (22 stations) or 57 % (39) of the network's edges lie on a route:

  | stations | signals | passed | detector MAE | GEH < 5 | teleports | collisions |
  | --- | --- | --- | --- | --- | --- | --- |
  | 22 | built (planned by netconvert, actuated) | 99.2 % (98.9 to 99.6) | 1.8 | 99 % | 82 | 2 |
  | 22 | recorded at 33 controllers | 97.9 % (97.3 to 98.5) | 3.6 | 97 % | 671 | 4 |
  | 39 | built | 96.0 % (93.1 to 97.6) | 5.9 | 96 % | 2,247 | 117 |
  | 39 | recorded at 33 controllers | 92.0 % (84.6 to 97.4) | 10.8 | 91 % | 7,837 | 219 |

- The record does not give less green. From the signal states of a baseline run (06 to 20 h, the 143 links): built
  as run, quartiles 0.33, 0.41, 0.53, mean 0.43; recorded 0.30, 0.53, 0.67, mean 0.50; less green as run than
  recorded on 81 links, more on 43. Built "as written" reads 0.46, 0.50, 0.91: do not compare an actuated program
  by its phase durations as written (one approach read 0.09 as written and 0.30 as run).
- So the record gives more green and less passes. The actuated program gives its green to the vehicles the
  simulation has; the record gives it where the traffic of that day was. The vehicles follow fitted routes, and
  counts do not fix routes. At the station that loses most on the 22 (hh_0297982, 96.1 % to 86.6 %) network and
  city agree on two lanes at the replayed approach; its recorded green share of 0.37 passes 1,318 an hour and the
  fitted routes send 1,401 of the station's vehicles there. Recorded control shows the route assumption; built,
  actuated control hides it. On the 22 stations the 10 with a replayed junction on their main route within 500 m
  lose 2.4 points and the other 12 gain 0.1; on the 39 it is 5.9 and 2.8, and one seed of five gridlocks.
- Before the crossing check the replay had 36 controllers and read 98.0 % and 90.5 %: three junctions with two
  crossing through streams green together cost 1.5 points on the 39.
- Tried and not kept, both on the 39 stations: the built phase order with hourly durations fitted to the recorded
  green share of each approach, for 87 junctions that cannot be replayed (78.6 %, 75.8 to 80.2: a
  fixed-time program, and approaches that run together in reality run one after the other); and a looser binding
  that lets an approach with another lane count take part when each exit road has one group (53 controllers,
  79.7 %, 75.3 to 82.1). Binding by lane with the same lane count is the line below which the replay does harm.

### 2026-12-16 Capacity first, then follow the queue: one wrong lane connection held three stations

- The FHWA order on the network with the city's connections, 1 Dec 2026, one seed run again with detectors and no
  parameter changed. It took five steps, and only the last named the cause.
- 1, what kind of shortfall: all of it is `not_inserted`, the calibrator found the start of its edge occupied.
- 2, a loop one metre before every stop line `stages.capacity` names and the signal states as run. Discharge
  headway of queued vehicles from the fourth of a platoon on: median 2.16 s over 65 lanes, quartiles 2.00, 2.16,
  2.55, loaded lanes 1.9 to 2.1 s. That is 1,800 vehicles an hour per lane: nothing for the driver model. Capacity
  (3600 / headway x green share in the counted peak hour, per lane) against the counted peak: only hh_0276921 is
  over (711 an hour against 1,162); every other approach is under 0.75.
- 3, an area detector on the first 12 m of the counted edges of the seven stations that fall short: the lane start
  is blocked as much while the next signal is green as while it is red. A queue from downstream, not storage in
  front of the point of insertion: moving the calibrator would not help.
- 4, fifteen-minute edge data along the main onward route: the queue of hh_0276921 stands from 06 to 22 h at
  0.5 m/s for about 480 m, through the Dammtor junction and on east; edges with four lanes are a quarter full.
  The signal at its head gives the approach a green share of 0.30 as run (the city recorded 0.32), so not green.
- 5, which lanes can be driven through that chain of short edges without a lane change: one. At an unsignalised
  node where a 13 m piece with five car lanes meets one with four, the second car lane led nowhere and the right
  exit lane had no car feeder. Vehicles sort into the one lane that goes on as far back as they can see, and the
  short edges allow no change later: 1 lane x 1,800 x 0.30 = 540 an hour, the 480 to 530 measured there all day.
- The orthophoto shows the lane lines running on past the side street. One connection added through
  `astra network aerial-edits` (second car lane to the right exit lane), five seeds, all 39 stations:

  | network | passed | detector MAE | GEH < 5 | teleports | collisions | lowest station |
  | --- | --- | --- | --- | --- | --- | --- |
  | with the city's connections | 97.1 % (96.2 to 97.8) | 4.4 | 97 % | 913 | 97 | 53 % |
  | and that one connection | 99.0 % (98.9 to 99.2) | 2.2 | 99 % | 116 | 78 | 83 % |

  hh_0276921 passes 53 % and then 87 %, hh_0274922 84 % and 100 %, hh_0274921 96.5 % and 100 %: the same queue
  held the two stations of the next road as well.
- `stages.capacity` looks at the first signal only, and no audit of the build counts the lanes that continue
  through a chain of short edges. Follow the route and count them before touching signals or drivers.
- `supply.signal_timing: arms` on this network: 84.0 % (80.3 to 86.3), MAE 20.2. Not a remedy here.
### 2026-12-16 Junctions against aerial photos: five edits read by the model, and what 0.2 m imagery can show

- `astra review junctions` draws each junction's orthophoto and the network at one extent with labels and a table;
  the reader writes typed edits with image and confidence; `astra network aerial-edits` applies them through
  `verify-edit`. First reading, by the model that drives ASTRA, on Hamburg's 2026 leaf-off orthophoto (0.2 m): the
  7 signal junctions downstream of the 8 weakest stations and 14 approaches near stations where a car lane leads
  nowhere (45 such approaches at signals in the box).
- What 0.2 m shows: lane lines, stop lines, islands, queues per lane, the extent of a junction. Turn arrows are
  blobs of 3 to 6 pixels and were not readable; most lanes that lead nowhere stayed undecided for that reason. No
  open imagery of central Hamburg is finer. Give `resolution_m` with the imagery; arrows need 0.05 to 0.08 m.
- Five edits were applied (540 s; each report: no lane outside the edit changed shape, no movement lost, no new
  green conflict), two were left out below confidence 0.6. Four are at one approach (edge 861022766, station
  hh_0296911): three queues at the stop line and three exit lanes ahead, the middle lane led nowhere. The city's
  lane data agrees on the two lanes the reading was sure of and also removes a hairpin right turn the photo could
  not decide.
- Hamburg big box, 1 Dec 2026, calibrators, seeds 1 to 5 of fit and run, every station enforced; a vehicle
  drives 1.7 km on average and 47 % (22 stations) or 57 % (39) of the network's edges lie on a route:

  | stations | network | passed | detector MAE | GEH < 5 | teleports | collisions |
  | --- | --- | --- | --- | --- | --- | --- |
  | 22 | product | 96.7 % (96.5 to 96.9) | 5.2 | 96 % | 1,140 | 17 |
  | 22 | 5 edits from photos | 98.5 % (98.3 to 98.7) | 2.7 | 98 % | 136 | 22 |
  | 22 | the city's connections, 79 approaches | 98.1 % (95.0 to 99.2) | 3.3 | 97 % | 441 | 3 |
  | 39 | product | 92.6 % (86.1 to 94.9) | 9.8 | 92 % | 3,374 | 100 |
  | 39 | 5 edits from photos | 96.5 % (95.3 to 97.2) | 5.1 | 95 % | 542 | 93 |
  | 39 | the city's connections | 97.1 % (96.2 to 97.8) | 4.4 | 97 % | 913 | 97 |

- The photos reach what the city's data reaches where the defect shows in the picture (hh_0296911: 48 %, then 82 %
  and 90 %). They do not where it is which lane feeds which exit lane (hh_0264921: 29 %, 55 % with the photo
  edits, 95 % with the city's data).
- No edit of junction shape was made yet (joins, stop lines, lane counts): a turn pocket over the last metres needs
  an edge split, which the edit path does not have. That is the next thing to add.

### 2026-12-16 The city's lane-to-road connections as a command: five points on all stations of the big box

- `astra source hamburg-lanes` and `astra network lane-movements` put the connections of Hamburg's signal service
  on the approaches that have the official number of car lanes: 79 of 371 bound approaches restated, 148 already
  as observed, 55 with fewer lanes than the city's data and 42 with more (left alone), 47 whose movements are
  not whole on the network. One connection changed outside them (a sidewalk into a walking area).
- netconvert keeps the signal programs of a network it reads. Where a restated approach has one connection more,
  the kept program has no state for the new link and SUMO refuses the network ("Invalid linkIndex"); on this network
  one controller. The twin had hidden it, because it plans the programs of a cut network again anyway. The command
  now checks every controller and has netconvert plan the programs again when one falls short
  (`signal_programs.planned_again`). The candidate it then writes is the network the runs below used, line for line.
- Hamburg big box, 1 Dec 2026, calibrators, seeds 1 to 5 of fit and run, every station enforced:

  | stations | network | passed | detector MAE | GEH < 5 | teleports | collisions | lowest station |
  | --- | --- | --- | --- | --- | --- | --- | --- |
  | all 39 | product | 92.6 % (86.1 to 94.9) | 9.8 | 92 % | 3,374 | 100 | 29 % |
  | all 39 | with the city's connections | 97.1 % (96.2 to 97.8) | 4.4 | 97 % | 913 | 97 | 53 % |
  | the 22 of the hand-cleaned network | product | 96.7 % (96.5 to 96.9) | 5.2 | 96 % | 1,140 | 17 | 56 % |
  | the 22 of the hand-cleaned network | with the city's connections | 98.1 % (95.0 to 99.2) | 3.3 | 97 % | 441 | 3 | 81 % |

- The largest single step: station hh_0264921 passes 29 % and then 95 %. Its three lanes led into lanes 1 to 3 of
  a four-lane exit, the city's data has them in lanes 0 to 2.
- What is left on the 39: hh_0276921 passes 53 % (counted peak 1,228 an hour against 880 an hour of green as
  written, and the city has four lanes on that approach where the network has three). The binding takes the
  approach edge that ends nearest to a lane; where two approach edges end side by side it gave one of them a lane
  of the other, so both read as a wrong lane count and stayed untouched. Bind such edges by the order of the lanes
  across the road next.
### 2026-12-16 The big Hamburg box on all 39 stations, not the 22 of the hand-cleaned network

- The 22 stations of the entry below are those a hand-cleaned corridor network holds; no command yields that
  subset. `astra source hamburg` returns 39 stations with counts for the box. Product default, 1 Dec 2026, five
  seeds of fit and run: 92.6 % passed (86.1 to 94.9), detector MAE 9.8 at a mean count of 118, GEH < 5 in 92 % of
  the intervals, teleports 3,374 (1,648 to 9,350), collisions 100; 4 to 15 edges under 90 %, the lowest 24 to
  38 %. On the 22: 96.7 %, MAE 5.2. Quote a result on every station the source command returns, and a subset
  only next to it with the rule that chose it.
- The three lowest stations (two seeds): hh_0264921 27 % (counted edge of 18 m, 40 m before a stop line, not above
  capacity in `stages.capacity`), hh_0296911 52 %, hh_0276921 54 % (counted peak 1,228 an hour against 880 an hour
  of green as written). One seed of five fell to 86.1 % with 9,350 teleports: read a single seed of this box as
  plus or minus four points.
- The small box read the same from the documented commands alone (all 15 stations, five seeds: 97.0 %, 96.5 to
  97.8, MAE 5.4) as with the reviewed mapping.
### 2026-12-15 What hand-made networks keep of the street network, and a scope for `select-roads`

Sixteen hand-made networks of the exam, each against the OSM extract of its date: OSM car roads cut at their
junctions, a segment kept when a car edge of the network runs within about 15 m of half of it.

- There are two kinds, not three. Inside a 200 m outline of its own area a network of an area keeps nearly every
  public street: residential and unclassified streets 95 % (InTAS), 91 % (Doerpfeldstrasse, later edit), 88 %
  (LuST), 86 % (Dublin centre), 80 % (MoST), 75 % (HaTS); main roads 92-98 %. Dead-end branches are kept less in
  two of them (Doerpfeldstrasse 47 % against 94 %, LuST 77 % against 91 %) and as much in the others. A network of
  a corridor keeps the roads studied and 0-30 % of the residential length around them.
- A first reading with a wider outline (400 m cells and their neighbours) had "district" networks keep 55-60 %
  and gave a rule: cut dead-end branches and streets more than 500 m from a main road. Tested on the four
  district cases against ASTRA's network of the same area, the rule agreed with the hand-made network on 63, 59,
  57 and 58 % of the minor-road length; keeping everything agrees on 56, 58, 58 and 62 %. The low share was the
  outline, not a choice of streets. The rule is not in the product.
- `astra network select-roads --scope corridor` keeps only the protected roads and the first edge of each street
  that meets them. Given the main roads the hand-made network holds, agreement on minor roads goes from 1-33 %
  (network as built) to 63-70 % (three Bologna cases), 84 % (Doerpfeldstrasse), 90 % (TAVF Hamburg), 98-100 %
  (two Dublin roads); the Bologna networks keep more side streets than a first piece. `--scope town` keeps all:
  79-100 % agreement on the five town cases.
- A corridor of only the counted ways does not carry a twin: on the big Hamburg box it leaves 129 edges in pieces,
  and `astra twin build` finds no route across a counted edge. Protect the whole route.
- What makers say (research note `2026-12-15-network-scope-statements.md`): almost nobody states a road-selection
  rule; extent follows demand zones or counters; inside it "all public road categories" stay and roads go by use
  (private, parking, pedestrian, cycle, rail).
- Scripts and tables: `/root/exp/next/detail` (`keepdrop.py`, `keepdrop_tight.py`, `eval_scope.py`, `kd-*.json`,
  `kt-*.json`, `es-*.json`).

### 2026-12-15 The big Hamburg box at the level of the human network: the map of the day and programs planned for the network

Hamburg big box, 22 stations, 1 Dec 2026, calibrators that delete no queued vehicle, seeds of fit and run. Every
station is enforced; this is how much counted flow the network takes, not a validation.

| network | seeds | passed | detector MAE | GEH < 5 | teleports | collisions |
| --- | --- | --- | --- | --- | --- | --- |
| hand-cleaned (2020) | 5 | 96.0 % | 7.2 | 95 % | 4,696 | 3,805 |
| ASTRA from the OSM of July 2020 (as in every entry below) | 5 | 83.6 % | 23.7 | 80 % | 2,183 | 105 |
| ASTRA from the OSM of 15 Dec 2026 | 2 | 91.2 % | 13.1 | 89 % | 1,830 | 217 |
| and its signal programs planned again for the passenger network (the product now) | 5 | 96.7 % | 5.2 | 96 % | 1,140 | 17 |
| netconvert with the recipe of the SUMO documentation, cars only, same OSM | 2 | 97.7 % | 3.7 | 96 % | 3,446 | 674 |

- The map. The box had been built from the 2020 extract to match the age of the human network, against counts
  and official lanes of 2026. Of 66 signal approaches with fewer car lanes than the city's signal service, 43 had
  the lanes OSM had in 2020 and 18 had no `lanes` tag; 21 of the 46 ways still there have other lane tags now.
  Build a twin from the map of its day.
- The programs. The passenger network is cut from the multimodal master and keeps the master's signal timeline,
  so cars wait through the phases of links the cut removed; holding those phases at 5 s was a patch.
  `netconvert --sumo-net-file ... --tls.rebuild` on the passenger network alone is worth 5.6 points and takes
  collisions from 217 to 17. The twin does it when the network holds such phases (`unserved_phases: replan`,
  the default); the small box goes from 95.4 % to 97.0 % (five seeds), teleports 218 to 79. A network without
  such phases (the human one) is not touched. The signal indices change, so the run uses a copy of the network.
- A correction to this session's own reading: "short pieces joined into signalised junctions" was first measured
  at +2.5 points. That netconvert pass had also planned every program again. With the programs equal, joining
  the pieces (89 junctions take in 291 chain nodes over edges under 15 m) loses 3 points (93.7 %): netconvert
  guesses the lanes of the joined approaches. Inside the join rounds of the build the same rule gave 66.6 % and
  12,500 teleports. Not kept. The fact behind it stands: 281 of 664 car approaches of signals are shorter than
  15 m in ASTRA's network, 39 of 151 in the human one, 88 of 401 with the documentation's recipe.
- Lane-to-road connections of the city's signal service (`sources/hamburg_lanes.py` reads them; 908 car lanes at 96
  intersections of the box): of the approaches with the official number of lanes, about 80 have other
  connections in the network and were restated. On replanned programs 96.9 % (95.0 and 98.7), with the joined
  pieces as well 97.2 % (96.8 and 97.6), teleports 226, collisions 6. Two seeds do not separate these from the
  96.7 % without them; the lower teleports are the reason to test it with more seeds. Not in the product.
- The documentation's recipe passes as much, and 697 of its 819 collisions lie at two priority nodes where a
  signalised junction stands: two streams of more than 20,000 vehicles a day pass through each other there. With
  the official connections it reads 99.9 %, with 791 collisions. ASTRA's network has the signal there.
- Did not help: widening approaches to the official number of lanes (90.5 %, collisions 217 to 480); making a
  yielding green a full green where nothing it yields to is green (44 links, no change).
- At the nine approaches where the queues of the 2020 network ended, a discharging lane passes a vehicle every
  2 s in both networks: the junction form does not lower the discharge per lane.
- Runs: `/root/exp/next/step1/prod/` (`big26r` is the product; `big26ts`, `big26join`, `big26jc`, `big26tc`,
  `big26w*` the experiments). Scripts: `/root/exp/next/net/join`, `/root/exp/next/learn`. Screenshots of the
  networks at the same places: `/root/exp/next/gui`.

### 2026-12-15 What the calibrators' passed share measured, and what it measures now

Read from `MSCalibrator.cpp` (v1_27_1), then measured. Unless said otherwise: Hamburg, 1 Dec 2026, full day,
calibrators' passed share; "5 seeds" is five seeds of fit and run, "5 runs" is five SUMO seeds on one fitted route set.

- Jam clearing fires on an ordinary red-light queue. A calibrator deletes every vehicle that enters while a lane
  holds at least four vehicles, is slower than `jamThreshold` times the limit and has its last vehicle within
  about 21 m of the lane start; a deleted vehicle counts towards the target and is not replaced. One road, one
  signal (42 s green in 90 s), 500 vehicles an hour arriving from upstream, all of which the signal passes: a
  counted edge of 60 m has 19 % deleted, 100 m 11 %, 200 m 2 %, 400 m none; at 750 an hour 34, 24, 12, 3 %.
  Thresholds from 0.05 to 0.9 only shift it; 0 turns it off. In the runs of the entries below, 75 to 97 % of the
  shortfall was deleted vehicles. All 22 counted edges of ASTRA's network are 143 m or shorter; the human network
  has eight of 128 m or longer and four that end at the border, so the old number fell with edge length.
- The product default is now `jamThreshold` 0 (`supply.calibrator_jam_threshold`). 5 seeds: human network 96.0 %
  (94.9 to 98.0), ASTRA's big box 83.6 % (82.7 to 84.4), small box 95.4 % (94.8 to 96.3); detector MAE 7.2, 23.7
  and 7.9 per 15 minutes; teleports 4,696, 2,183, 218; collisions 3,805, 105, 15. With the old 0.5, 5 runs:
  96.6 %, 79.3 %, 89.7 %. The gap between the two networks is 12 points, not 18.
- Seeds: the SUMO seed moves a number by 0.3 points, the seed of the route fit by 1.5 (human network 98.6 % on
  the routes of seed 42, 94.9 to 98.0 over five fits). Vary both.
- Where to count does not matter: vehicles that leave the counted edge at its downstream end (edgeData `left`
  plus `arrived` minus `vaporized` minus `teleported`; `left` includes vaporized vehicles) equal the
  calibrators' own count within 0.3 points in every run. What mattered was the deleting.
- A calibrator inserts late. It waits for upstream vehicles while it could still catch up at one vehicle per
  three seconds: 500 an hour in a 15-minute interval comes as nothing for 6 minutes, then 850 to 900 an hour;
  200 an hour as nothing for 10 minutes, then 720. Pieces of 60 s cure the single road (87.5 % to 99.2 % at 700
  an hour on 100 m) and nothing in Hamburg (ASTRA 83.6 % to 83.4 %, human 98.6 % to 97.7 %, 3 runs) while
  surplus removals rise from 2 % to 7 % of the count. Paris counts are hourly: there 5-minute pieces are worth
  5 points with 300 m tails (83.9 % to 88.9 %) and with the old threshold (77.5 % to 82.9 %, one run). The
  product now cuts a counted interval longer than 15 minutes into 5-minute flows.
- Paris without deleting gridlocks: 52.7 % (3 runs), 28,200 teleports, against 77.5 % with the old threshold,
  which deleted 17.6 % of the counted vehicles at the counters, one per block. Pieces do not help it (51 to 56 %).
  Tails do: onward routes cut after 600 m 72.0 %, after 300 m 83.9 %, teleports 6,600 and 1,400 (2 to 3 runs).
  The small Hamburg box does not need it (95.1 % uncut, 94.9 % at 600 m). A rule for where a route ends is the
  open decision; the product has none yet, so its Paris default is the gridlock.
- Where ASTRA's big box loses its vehicles (one seed, the worst hour of the ten stations under 95 %): at the
  nine approaches where their queues end, queued lanes discharge at about 2 s per vehicle in both networks, so
  the junction form is not it. Over the day four approaches pass less than their counterpart in the human
  network (7,044 against 22,280 vehicles at the worst: three lanes and 36 s green against four lanes and 75 s;
  the city's signal service has four lanes there), three pass the same (the fitted routes send more vehicles
  into them) and two more. Two stations and 40 % of a third queue at places the human network does not contain.
  Against the official ingress lanes ASTRA's network has fewer lanes on 19 % of 352 approaches, the human one
  on 6 % of 142 and more on 15 %. Scripts and runs: `/root/exp/next/step1`, `/root/exp/next/learn`.

### 2026-12-15 Fitting ASTRA's Hamburg network to the human one, part by part

Owner's idea: make ASTRA's network like the human one by code, measure what each kind of change is worth, then
turn what matters into rules and test those on the other human networks. All numbers: same 22 stations with
counts, 1 Dec 2026, one seed, the calibrators' own passed share (human network 96.6 %, ASTRA as built 78.8 %).

- The human network's car lanes and their connections put on ASTRA's network through the observed-lane table
  (62 of 290 approaches had fewer lanes): 82.0 %. Then the 42 signals on the corridor the human network does
  not have made free for cars: 83.7 %. Then the human signal programs on 39 junctions, each car link taking
  the states of the human link with the same headings: 84.0 %. Lanes, connections, signal presence and
  programs together close 5 of 18 points.
- ASTRA's network cut to the edges on the human corridor (30 km of 199): 90.5 %, teleports 1,233 to 16. Cut to
  main roads by class instead (primary to tertiary, 77 km): 78.2 %. So it is not the side streets.
- It is how far a vehicle drives after its counter. Same network as built, nothing changed but the onward
  routes cut after a distance: uncut 78.8 %, 1,200 m 81.9 %, 600 m 89.3 %, 300 m 90.5 % (no teleport, no
  collision). A calibrated vehicle sent on to the border of a 199 km network crosses junctions nobody has data
  for, jams there, and the jam reaches back to the counter. The human corridor lets it leave after a few
  hundred metres. The shorter the tail, the easier the number: at 0 m it is 100 % by construction, so a tail
  length is a statement of what the twin covers and must be the same on both sides of any comparison.
- With 600 m tails on both: human 97.2 %, ASTRA as built 89.3 %, with the lane-count rule 89.7 %, with the
  city's lanes 86.2 %, with human lanes and signals 88.8 %; small box 89.9 %; Paris 80.0 % (300 m: 82.7 %).
  The transplanted lanes and signals do not help once the tails are short.
- What is left at 300 m sits at two stations. The larger (27,118 vehicles a day, half of ASTRA's shortfall):
  in the human network it lies on a 1.4 km edge that ends at the border, with no junction after it; in ASTRA's
  network the road goes on 250 m to a signal with 15 s of green in 90 s. The human network passes that count
  because it stops there. The reference is not like for like at its biggest station.
- Webster splits from the fitted routes, made fixed-time, for calibrated runs: worse everywhere (Hamburg big
  box 78.8 % to 73.2 %, small box 89.7 % to 84.1 %, Paris 79.0 % to 70.5 %). Not kept.
- Giving the signal after a counted edge the green its counted peak needs (15 of 20 such controllers retimed
  in the big box, 95 of 137 in Paris; a script, not kept): Hamburg big box 78.8 % to 79.6 %, small box 89.7 %
  to 90.0 %, Paris 79.0 % to 76.9 %; with 600 m tails 89.3 % to 90.9 %, 89.9 % to 91.3 %, 80.0 % to 80.0 %.
- Where this stands: the tail length is the one large factor. Lanes, connections, signal presence, signal
  programs and count-driven greens are each worth one to three points and add nothing once the tails are
  short. Before more experiments: a survey of how published count-driven twins handle the traffic between
  and beyond their counters, and how they validate.

### 2026-12-14 An independent review: what the calibrated numbers measure

A second agent recomputed every number below from the raw files and reran two runs (identical). The arithmetic
held; the reading did not. Read this entry before quoting any number of the entry after it.

- Every vehicle of a calibrated run comes from a calibrator; the fitted vehicles only give the routes onward.
  In Hamburg 64-84 % of the counted vehicles were inserted on the counted edge itself, a few metres before the
  loop, and a vehicle drives 1.1-1.6 km (Paris 0.4-0.5 km). The detector error is therefore not a fit quality.
  It is the flow a calibrator could not push onto its edge because the edge was full: 99 % of it is undercount,
  and three to five stations carry most of it. It says nothing about routes, travel times or uncounted roads.
- Calibrators take jammed vehicles out again: 5 % of the inserted vehicles on the human network, 15-24 % on
  ASTRA's Hamburg networks, 32-45 % in Paris. A loop near the start of an edge has counted them. The README
  run reads MAE 12.3 and 91.7 % on the loops and 16.1 and 88.8 % on the calibrators' own count. The manifest
  now reports `passed_share` and `cleared_share_of_inserted`; quote them with every error.
- Leaving out the phases that serve no link of the network (the default for a day) was a gift to cars, not a
  correction: on the changed programs the car green share rose from 0.48 to 0.71 and 72 of 300 programs kept
  green and yellow only. The city's own signals give the best-served car group 0.49, 0.60, 0.69 (quartiles);
  the programs as built give 0.37, 0.47, 0.86, with those phases held at 5 s 0.40, 0.63, 0.91, without them
  0.41, 0.83, 0.93. The default is now `unserved_phases: shorten`; `skip` and `keep` are explicit. The counts
  "241 of 300" and "330 of 379" below came from the experiment script; the product rule touched 119 and 241.
- With that default the step disappears. Hamburg, same 22 stations with counts (27 mapped), 1 Dec 2026, one
  seed, detector MAE / calibrators' passed share / cleared share of inserted:
  human network 5.0 / 96.6 % / 5 %; ASTRA's network with the programs as built 28.1 / 79.1 % / 24 %; phases
  shortened 28.5 / 78.8 % / 24 %; with the lane-count rule 25.5 / 81.3 % / 21 %; with the city's lanes and
  connections (experiment) 19.5 / 86.0 % / 18 %. Small box 13.0 / 89.7 % / 15 %. Paris MAE 107.6 per hour,
  79.0 %, 41 %. What moved the result is lanes. The 22.1, 17.7, 16.9, 14.8, 9.6 and 15.8 % further down were
  measured with `skip` and are not the state of the product.
- The human network's 5.0 has about 2,900 junction collisions a day at three junctions, where conflicting
  streams pass through each other and the collider is teleported. It is a reference, not a clean one.
- `signal_timing: arms` helped on the network as built and hurt on the network with the city's lanes, and it
  multiplies collisions (22 to 129, 220 to 636). One seed cannot read differences of one or two vehicles.
- There is no out-of-sample evidence for any of these twins: the one held-out test is worse than a constant.
- Smaller things put right or still open: Bad Hersfeld's mean falls through the join merge and the lane rule
  (99.1 %, 98.1 %, 97.2 %; the median stays near 99.7 %); two GEH conventions were in use (on counts scaled
  to an hour, and on the 15-minute counts as they are); the big Hamburg box is built from a 2020 extract
  against 2026 counts because the human network is from 2020; no number here has more than one seed.

### 2026-12-13 The same stations on the human network and on ASTRA's; a second city

- Like for like at last: Hamburg, the 27 stations the human corridor network holds, the day of 1 Dec 2026,
  calibrators on both. Human network: MAE 5.0 per 15 minutes, 97 % of the counted vehicles. The network ASTRA
  builds for the same box (6.6 x 2.9 km): MAE 28.8, 80 %, 12 of 22 counted edges under 90 %. The 12.3 of the
  README is the 3 x 2 km box. The gap is the network, not the calibration: compare the two networks downstream
  of the edges in `stages.run.calibrators.edges`, station by station.
- Paris (`astra source paris`, 24 Nov 2026, 2.325,48.850,2.365,48.872): the whole chain runs without a manual
  step: 260 of 277 counted arcs bind by heading, 174 edges get a calibrator. 73 % of 2.2 million counted
  crossings pass (WAPE 27 %, GEH < 5 in 63 % of the hours); 107 of 174 edges are under 90 %; 7,850 teleports.
  Consecutive arcs of one street are counted, so calibrators stand a block apart.
- `supply.reroute_period_s: 60` changed little: Paris 73 % to 75 % and half the teleports, the small Hamburg box
  88.8 % to 89.7 %. This does not measure rerouting. SUMO averages travel times over 180 steps by default, here
  90 minutes, so cars hardly saw a new jam: on a blocked test road 0 of 299 cars drove round it, 141 with an
  average over 10 minutes, which the setting uses now. Neither case has been run again; the same holds for the
  Madrid run with rerouting every 60 s.
- Seen side by side with the human network: downstream of one counted section the human corridor has only the
  main road, while ASTRA's network lets the fitted route turn into a one-lane street with a yielding green.
  Candidate routes are now routed with duarouter's `--weights.priority-factor 5`, which keeps them on main
  roads: Paris 73 % to 77.5 % and 7,850 teleports to 3,290; Hamburg big box 79.7 % to 80.1 %, teleports 2,645
  to 1,765, collisions 582 to 72; small box 91.7 % to 90.6 %, teleports 160 to 16. Cleaner runs, no jump.
- Where the big Hamburg box loses its vehicles: an `edgeData` output of the run, each short edge followed along
  its most used onward route to the last slow edge. Twelve stations end at seven junctions; four of them at
  Millerntorplatz (junction 16334344). There the human network has four approaches and two green groups of 33 s;
  ASTRA's has five (two carriageways arrive side by side) and four groups of 15-20 s, because netconvert pairs
  single edges. A run-time program that lets arms facing each other or arriving side by side share a green
  (turns yield, right turns do not decide the arm) rewrote 35 programs: 80.1 % to 82.8 %, MAE 28.1 to 24.4,
  the Millerntorplatz stations +15 to +20 points. In the product as `supply.signal_timing: arms`, a setting of
  the run, not of the network: Hamburg big box 80.1 % to 82.2 % (MAE 28.1 to 25.1), small box 90.6 % to 90.3 %
  with 231 teleports instead of 16, Paris 77.5 % to 78.3 % with 1,974 collisions instead of 1,180. It helps
  where this pattern is the bottleneck and costs a little elsewhere, so it is not the default. Phases that
  serve crossings only are not merged yet.
- The largest step so far: the passenger network is cut from the multimodal master, and its signal programs keep
  the green phases of approaches the cut removed (bus, tram and cycle edges). Cars wait through them at an empty
  junction: 241 of 300 programs of the big Hamburg box and 330 of 379 in Paris hold such phases. A run-time
  program without the phases that are red for every link the network still has (together with the arm
  programs): Hamburg big box 82.2 % to 88.4 % (MAE 25.1 to 16.5), small box 90.3 % to 93.0 % (MAE 14.2 to 10.3,
  GEH < 5 in 94 % of the intervals), Paris 78.3 % to 88.4 % (WAPE 21.8 % to 11.7 %, GEH < 5 in 82 % of the
  hours). That script also dropped every clearance phase. In the product (`twin_supply.served_programs`, the
  default of a twin run, `unserved_phases: keep` turns it off) the clearance after a phase that serves a link
  stays: Hamburg small box MAE 13.8 to 9.6 (93.5 %), big box 28.1 to 22.1 and 17.7 with `signal_timing: arms`
  (87.6 %), Paris WAPE 22.6 % to 15.8 % and 14.5 % with arms (85.6 %). Two tries were needed: the layer cut
  also cuts the state columns of the removed links, so an unserved green shows as a long phase that is red
  everywhere, and its yellow and clearance as short ones after it. The layer cut keeps the master's signal
  timeline on purpose, so this belongs to the run.
- What Hamburg's signals really do (`HH_STA_traffic_lights` on tld.iot.hamburg.de, 92 intersections of the big
  box, 8 Dec 2026 07-08 UTC): 69 % of the car signal groups run a 90 s cycle; the green share of a car group
  has quartiles 0.21, 0.33, 0.52; the best-served car group of an intersection has 0.49, 0.60, 0.69. In the
  network ASTRA builds the same three numbers per car link are 0.00, 0.29, 0.47 and 0.38, 0.47, 0.86: a
  quarter of the car links have no protected green at all. The box has 92 official intersections; ASTRA's
  network has 300 signal programs there, the human corridor 43.
- The service gives every connection a lane-level line and its signal group, so observed states can be put on
  the network by geometry. A first matching (stop line within 25 m, headings within 40-50 degrees) finds the
  official connection for 40 % of the signal-controlled car connections of ASTRA's network (55 programs
  completely, 161 not at all) and for 66 % of the human network's. The server keeps about ten days, so the
  twin's day must lie inside that window; Paris publishes no signal timing.
- Correction to the count above: the service does not cover every signal of the box. Of ASTRA's 303 signal
  nodes 194 lie inside the 93 official intersections, 2.1 per intersection (55 intersections hold one, 38 hold
  two to nine); 109 of the 194 are crossing-like nodes the road passes straight through, each with a program of
  its own where the city runs one controller. Letting cars pass them freely moved little (MAE 17.7 to 16.7
  for those within 60 m of a signalised junction, 15.9 for all), and `_STOP_LINE_CROSSING_SIGNALS = "demote"`
  touches only 12 of them (21.8 against 22.1).
- Observed states replayed (8 Dec 2026, 1.5 million state changes of 324 car signal groups, static programs
  for the junctions with 60 % of their car links matched and one official intersection): worse than the
  inferred programs, twice. First try MAE 33.0 against 18.0: 21 car links never got green, and a dark signal
  (code 0, a crossing signal at rest) was mapped to blinking instead of free. Second try, both put right and
  57 junctions replayed: 28.0. What is left is the matching itself: a link without an official partner takes
  the group of another link of its edge, and edges are matched, not lanes. Do not trust a replay before each
  junction's green shares per approach have been compared with the official ones. The same day without
  replay: human network MAE 5.6, ASTRA 21.9, with arms 18.0, as on 1 Dec.
- After the two fixes above the big box loses most at two stations (47 % and 35 % pass). The first queues
  780 m to junction 122354, which the human network has without a signal and with two through lanes where
  ASTRA's approach edge has two lanes and one connection.
- Lane counts, measured against the human network on the 319 ways (per direction) both hold: ASTRA's network had
  fewer car lanes on 68, by one on 52, by two on 13, by three on 3. The largest queue of the box ended where
  a two-lane primary runs into a one-way secondary without a `lanes` tag, which netconvert builds with one lane.
  `osm_lanes` now gives a one-way main road without a lane count the count of the roads it continues (73 of 85
  such ways in the box): MAE 22.1 to 20.0 and teleports 1,378 to 449 with the default programs, 17.7 to 16.9
  with arms, the station behind that queue 47 % to 61 %. What is left of the difference is not in the OSM
  tags: 19 ways the human widened by a lane over the last 5 to 70 m before a junction, 32 the human made wider
  over their whole length (among them ways whose tags ASTRA follows exactly), 9 two-way ways without a tag.
- The lane-count rule on the exam, same trips, 10 seeds: Dublin DCC 98.9 % to 99.9 %, Turin centre 96.4 % to
  96.3 %, Luxembourg 99.9 % to 99.8 %, ten cases at 100 % before and after, Bad Hersfeld with 20 seeds a median
  of 99.7 % before and after, Ingolstadt a median of 97.4 % against 98.8 % with three seeds under 90 % on both
  sides; Brunswick 98.7 % before and 98.6 % after (8 full runs). A run stopped by a time limit still writes its statistics: three "collapsed"
  seeds here were runs cut at 555-904 simulated seconds. Check the simulated duration before believing one.
- Lane counts from the city's own data (`approach_lanes`, an experiment switch, not merged): Hamburg publishes
  every lane of its signalised intersections. Against 850 official car lanes, ASTRA's network had fewer lanes
  on 18 % of 352 approaches and the human network on 6 % of 142. Widening 60 approach edges to the official
  count leaves 4 % short. With the default programs MAE 20.0 to 16.5 and the worst station 61 % to 94 %, but
  another station falls from 66 % to 31 % and collisions rise from 22 to 387; with arm programs 16.9 to 18.1.
  The widened edges get their connections from netconvert; the official data names the exit lane of every
  lane and is the next thing to use.
- Car lanes that end at a junction without a connection while a neighbour goes on: 6 % and 7 % of the
  multi-lane approach edges of the two Hamburg networks, 15 % in Paris, 1 % in the human network. Connecting
  them to the free target lane beside their neighbour's (branch `claude/dead-lanes`) reaches 10 edges in
  Hamburg and none in Paris: the target edge has no lane to take them. It is the same lack of lanes seen from
  the other side, so no rule was added.
- Next junctions on the list: a crossing-only signal (junction 6181164355, one car approach, 24 s of 90 s green
  for cars, the human network has no signal within 400 m) and an approach where one of three lanes continues.
- Stations without a calibrator cannot be predicted from the others. Tried on the human network with 6 of 22
  held out (MAE 84 with calibrators alone): the fitted vehicles driven in from the border as well give 73.5
  and ruin the calibrated stations (5.3 to 45.7); with rerouting 61 and 17.7. The fitted routes alone, without
  a simulation, give 76.5. Guessing a station from the others (leave one out, flow per lane times lanes) is
  off by 54 at a mean of 140 in Hamburg and by 208 at a mean of 512 in Paris, about 40 % in both: that is
  what counts say about a road without a counter. Traffic that crosses no counter is not in the data.
- Car connections following OSM `turn:lanes` (branch `claude/arm-phases`, not merged): frees one stuck Hamburg
  section (45 % to 73 %) and costs two others; MAE 12.3 to 13.5; exam so far Bad Hersfeld 99.2 % to 96.4 %,
  Dublin DCC 98.9 % to 99.2 %, ten cases unchanged, four not run.
### 2026-12-15 The dynamic fit reads an interval nobody counted as full

- Symptom: `fit_method: dynamic` gives a counted edge no room in an interval without a count. One route over the
  edges a and b, two intervals of 300 s: the count 3 on b in the first interval alone fits 3 vehicles; with a
  count of 1 on a in the second interval added it fits none, because the first interval of a is unknown.
- This is the rule "a missing interval is unknown, not zero" broken inside the fit (`twin_calibration._Room`).
  Not fixed: it needs a rule for how many vehicles may pass a counted edge in an interval nobody counted.
  `tests/test_invariant_twin_sampling.py` holds the case as an expected failure. `fit_method: calibrators` does
  not use this code.

### 2026-12-12 Counts are met by calibrators, not by fitted vehicles

- Fitting vehicles and departure times to counts failed in the peak for two reasons that no tuning removed: counts
  do not fix how many vehicles there are (the dynamic fit made 1.3 counted crossings per vehicle and 49,000
  vehicles on the human Hamburg network; a two-step routeSampler 1.9 and 35,500), and a vehicle held up anywhere
  upstream misses every count downstream. Wrong guesses on the way: routes starting on residential streets,
  departure lane and speed, Webster retiming of actuated programs, signals next to detectors.
- SUMO's calibrators settle it (`fit_method: calibrators`): each counted edge adds and removes vehicles to hold
  its count. Hamburg, 15-minute counts of 1 Dec 2026 over the whole day, human network, 22 counted edges: MAE 5.0
  vehicles per interval at a mean of 140 (Poisson floor 8.5), 95 % of intervals with GEH < 5. Counts of 2 Dec
  calibrated again: 5.0. The two days differ from each other by 18.6.
- This is not validation. With 6 of 22 stations held out, those read MAE 84 (WAPE 69 %), worse than guessing
  the mean of the other stations (40): three got almost no traffic because nothing is inserted upstream of them.
  Counts say nothing certain about roads without a counter; report held-out stations whenever a twin is shown.
- The same run on the network ASTRA built for the smaller Hamburg box (92 km of edges; the human network is a
  47 km corridor, so the two are not like for like) passed 77 % of the counted vehicles at first (MAE 32). Two
  causes, found from `stages.run.calibrators.edges` and the jam teleports in `sumo.log`, see "Settled" below.
  After both: MAE 12.3, 91.7 % of the counted vehicles, GEH < 5 in 89 % of the hours.
- Open: two counted sections of one road still pass 45 % and 61 % (edges 521045495 and -521045494). At the
  signal next to the first, the two turns of the side road arrive on two parallel edges and get a green phase
  each (three 21 s greens where the human network has two of 35 s and 49 s).

### Morning peak twin does not run (Hamburg, Zurich)

- Symptom: the demand fitted to 06:00-10:00 counts stands still; 6-17 % of vehicles arrive in every variant tried.
- Not the cause, each tested alone: routes starting on residential streets (major-road-only routes: 34 % arrive,
  15,700 vehicles cannot enter); retiming signals by Webster's method (it changes fixed-time programs only, and
  every program is actuated now, so it changed nothing).
- Cause 1, confirmed: too many vehicles. Candidate routes were built around one detector each, so a vehicle crossed
  1.3 detectors and 44,931 crossings needed 34,914 vehicles. With detector-to-detector routes and routeSampler's
  `--minimize-vehicles` the same counts need 14,445. Neither number is the truth: counts do not fix it.
- Not the cause either: the signals next to the detectors. As written, one approach cannot pass its count (edge
  199239119, Hamburg: 18 s of green in 90 s, 1,560 vehicles an hour counted, about 720 passable). But the program
  is actuated and may stretch that green to 50 s, which passes about 2,100; with the longest greens none of the 14
  checked detectors is above capacity. `stages.capacity` of the twin reports both ratios before the fit.
- With 14,445 vehicles the run still stands still (17 % arrive): the jam forms at junctions the routes pass, not at
  the counted approaches.
- Next: build candidate routes the way SUMO documents it (randomTrips from the fringe, fastest paths, routeSampler in two steps)
  instead of around detectors. Published count-only city fits have a mixed record: Wildau worked, Munich broke
  down after about 15 minutes.

### Signal junctions are still about twice as many as in the human networks

- After the junction rules below: Hanover 110 against 58, Brunswick 417 against 211.
- What is left are mostly crossing signals away from junctions. Not addressed.

## Settled

### 2026-12-29 One intersection became one junction or not by the length of its cycle

- Symptom: with 50 km/h on untagged town roads one Ingolstadt intersection was built from 6 pieces, before from one
  (16,306 against 16,301 roads). No road near it had changed its shape.
- Cause: a stop-line centre turns the signals of its approaches into plain nodes, and the join step follows only the
  nodes of one controller. At 100 km/h the centre's program was over the 90 s limit, the centre was taken apart, its
  signals kept their controller and all 24 nodes joined. At 50 km/h the centre stayed, and three of its signals and two
  nodes behind them stayed outside. Netconvert's own clusters do not hold these nodes; they had no part in it.
- Fix: a join that holds a whole centre takes in the signals this centre took from the controller that netconvert's
  reference build has them in together with a node of the centre, up to 75 m across
  (`split_junctions._take_in_centre_signals`). When a check drops the wider join, the junction is joined without them.
  Signals that stay outside are listed with the reason (`centre_signals_left_out`).
- Decided by: builds of four cities compared join by join. Ingolstadt has the joins and roads of the build before the
  speed rule again; Hamburg 5 of 871 joins take in more nodes, Paris 1 of 1,060, Zurich none. No turn was lost in Hamburg
  and Paris, every program stays at 90 s. On aerial photos each of the six is one intersection. One Hamburg join is 84 m
  across, because the approach splits are looked for afterwards with their own limit of 110 m. Not driven.
- Beware: a signal that the series check demotes is lost to the join step in the same way. The speed rule alone
  changed one more Hamburg junction so (An der Alster at Holzdamm: 3 joins of 2 nodes, now one of 9). Not addressed.

### 2026-12-28 Untagged main roads at 80 and 100 km/h in a town, and signal stages for nobody

- Symptom: with the trips of the hand-made Ingolstadt network (2020 extract), ASTRA's network brought 88 % of the cars
  home from 7 to 9 h and fell to 14 km/h; the hand-made network with netconvert's own actuated programs 98.5 % and 33.5.
- Causes: (1) `astra build` handed over the programs of the multimodal master, 11 % of the signal time was green for no
  car. (2) 576 main roads without a speed tag kept netconvert's class default of 80 or 100 km/h. Above 70 km/h
  (`--tls.minor-left.max-speed`) a left turn may not give way in the green of its approach, and one with a lane of its own
  gets only a stage of its own, written with 6 s.
- Fix: a build that writes only the `vehicle` layer plans the lights again (`car_signals`), and primary, secondary and
  tertiary roads without any speed tag get 50 km/h inside a built-up area (`core/osm_speeds.py`).
- Decided by: three seeds, 98.2 % home and 32.9 km/h at 9:00 with both; planning the lights alone gave 93.6 and 92.3 % (two seeds).
  The trial rule worked road by road and capped untagged approaches at lights at 70 km/h; the build works way by way
  without that cap. Its network differs from the driven one in the speed of 67 of 16,301 roads and was not driven.
- No gain, left out: joining short roads before a light and leading idle lanes on (98.4 %, 32.9 km/h; some turns lost
  half of their written green), and the lane counts of the hand-made network at 99 % of the matched approaches (98.3 %).
- **It does not explain the jam in the corrected Hamburg network**: that network has no car road above 50 km/h, and
  0.5 % of its signal time serves no car. In the raw networks of Hamburg, Zurich and Paris the speed rule changes 4, 2
  and 2 roads, so these cities do not test it. Ingolstadt was looked at while the rule was made.
- Beware: stage lengths in the file of an actuated light are nominal. Overload counted from them (29 approaches) did not
  foretell which change would help.

### 2026-12-25 A late edit of one junction made it forget which streams cross

- Symptom: after a slip road was put into a finished network, a left turn no longer gave way to the opposite stream,
  and two opposite streams 9 m apart counted as crossing. Every road, turn and stage was as ordered; the checks of
  roads, turns and greens, a drive at 5 % traffic and the reading of pictures had not shown it.
- Cause: netconvert 1.27.1 works out the junction's table of crossing streams anew in every run, also when only a signal
  program is loaded. The table was right after the run that put the road in and wrong after a later one. Why it came
  out differently is not known; seen at one junction.
- `astra network check-change` names it. Run it on the first and the last file of a build, not after the edit alone,
  with a list of what the edit was meant to touch. Of the 20 faults planted in each of two cities it finds 20.

### 2026-12-22 Stated priorities where SUMO misses a crossing: more collisions, not fewer

- Symptom: 65 pairs of car streams in the big Hamburg box cross inside a junction and are not registered as conflicting.
- Cause: netconvert compares the order in which the four roads lie around the junction's centre, never the driven
  curves (`NBRequest::setBlocking`). In 46 of the 52 pairs between two roads the roads do not interleave around the
  centre and the curves cross all the same; in 33 of them one turn is sharper than 100 degrees.
- Tried: `<prohibition>` entries for 45 pairs of streams (straight on before a turn, then the higher road class, then the
  smaller bend). The unregistered pairs fall from 65 to 16. With random trips and junction collisions checked, seeds 1 to
  3, vehicles that collide go from 23, 8 and 9 to 23, 31 and 25: one junction (cluster_16738072) has 7, 18 and 14 where
  the control has 1, 0 and 0, and the places meant to gain do not change. Why that junction gets worse was not traced.
- Not kept. Most collisions (28 of 35 in the network without the entries) happen at junctions that have no such pair.

### 2026-12-22 Comparing turns does not show a turn that no car can reach

- Symptom: closing the bus lanes cut a right turn at Steintorwall in Hamburg off for every car. All road-to-road
  turns were still there, the city's lane table agreed, and the exams with ten seeds were clean. One of 100 test trips
  that never arrived showed it.
- Cause: the bus lane began between the car lanes. All cars came in on its left and the turn lay on its right.
- Follow the lanes over several roads: `lane_joins.undrivable_paths`, in every build report as `plain_finish.drivable`. It found
  a second case in Dublin M50 at once.
- Lane tags mislead in two more ways. `--osm.lane-access` gives the first value to the leftmost lane whatever the count, and
  the values count cycle lanes that `lanes` leaves out: 28 edges of a raw Hamburg conversion lost a real car lane.
  And `bicycle:lanes=designated` closes nothing by itself: Madrid marks its 30 km/h lanes with it.
- netconvert's own `--osm.turn-lanes` follows painted arrows, adding and removing, but loses turns that nobody painted: 11
  more of the 642 turns of the city's table were missing. The build uses its own rule for that reason.

### 2026-12-16 A reproduction by another vendor's model: preflight named another SUMO, two GEH figures had one name

- A model of another vendor reproduced the 39-station Hamburg row from a fresh clone with the README and `astra`
  commands only: 93.2 % passed and MAE 9.2 on one seed, against 92.6 % (86.1 to 94.9) and 9.8 over five.
- It found `astra preflight` reporting SUMO 1.28.0 from `PATH` while the run's log said 1.27.1. Every command takes
  the SUMO programs of the locked `eclipse-sumo` package; preflight asked `PATH`. Preflight now resolves them the
  same way.
- It found two `GEH_lt5_percent` in one manifest, 91.4 % and 93.8 %: the scorecards scale counts to hourly flows,
  `stages.comparison.<role>` takes the 15-minute counts as they are. Both now carry `GEH_basis` (`hourly_flow`,
  `interval_count`). Quote the scorecard.
- The record of a build said `tls_aggregation: blocked (fail)`. netconvert 1.27.1 crashes on that optional variant
  on this network in every retry; the reason now says `netconvert_crashed_variant_not_written`. The networks of the
  handoff do not come from the variant.

### 2026-12-16 A build that asked for cars only got none of the junction rules

- Symptom: an independent rerun of the Hamburg twin from the documentation built with `traffic_layers: passenger`,
  as the build guide advised for a one-line request. The build ended `fail`, the network had 869 signal controllers
  where the published one has 281, and a day of counts passed 78.6 % with 19,830 teleports (one seed) against
  96.7 %. The Zurich entry of 2026-12-10 below was the same thing.
- Cause: the junction joins, the signal groups and the cycle check work on the multimodal master. A request without
  bicycle or pedestrian built the vehicle roads alone with netconvert's own signal joins.
- Fix: every standard build makes the multimodal master; a request without bicycle or pedestrian builds it with
  both and writes only the vehicle layer cut from it. The big Hamburg box built with `passenger` from the same OSM
  extract is now the published network line for line below the file header (5,525 edges, 281 controllers, 13,763
  connections), in 558 s instead of 143 s.

### 2026-12-15 Hours and windows were scored from incomplete blocks

- `twin_metrics.aggregate` took the fullest block it found for a complete one. Where no detector had one complete
  hour (or the window had a gap at every detector), partial sums were scored as hours and windows: three known
  quarter hours of four counted as an hour. It now takes the interval length and keeps a block only with all its
  intervals. Found by two property tests written independently.
- `per_hour` and `per_window` of a scorecard written before this can be wrong for counts with a gap in every
  hour; `per_interval` is not affected.

### 2026-12-15 Every SUMO start through TraCI waited a second

- `traci.connect` sleeps one second after a refused connection, and the first try is always refused because SUMO
  opens its port some tens of milliseconds after it starts. The loaded link observation of an edit check (three
  networks) and the stall monitor paid it per SUMO process; so did every test that used `traci.start`.
- `core/traci_connect.connect_when_listening` tries every 20 ms; tests start SUMO through `tests/native_sumo.py`.
  Full suite on one machine: 482 s to 184 s. Use these two instead of `traci.connect` and `traci.start`.
- 2026-12-22: it gave up after 3 seconds, and with a load of about 30 SUMO needed 10. The twin then ended as
  `detector_bins_missing`. It now waits 60 seconds for a living process, and the reason is `no_connection_to_sumo` or
  `sumo_ended_at_start`.

### 2026-12-12 Half of an intersection stayed outside its junction; random routes turned around

- Symptom: on the Hamburg twin network the calibrators could insert 38-71 % of the count around junction
  266197514. The intersection was two junctions, a signalised join of 17 nodes and an unsignalised join of 4,
  with nine edges of 0.2-6 m between them. Turning every signal off did not help (70 % against 77 % overall).
- Cause: a group found in the second join round that contains a junction joined in the first round waited and
  was never built (26 such groups on this network). Now it becomes one join with the earlier joins
  (`_MERGE_LATER_JOINS`), checked against the network before any join, and falls back to the earlier joins when
  the guard drops it. Hamburg: signal junctions 190 to 171, calibrated day MAE 32.0 to 17.5, teleports 3,907 to 946.
- Exam, same trips, arrived share, full runs only: Turin centre 93.5 % to 96.4 %, Luxembourg 99.4 % to 99.9 %,
  Dublin DCC 98.0 % to 98.9 %, nine cases stay at 100 %. Not better everywhere, 20 seeds each: Ingolstadt's
  median rises from 95.6 % to 98.8 % but 3 seeds instead of 1 end under 90 %; Brunswick falls from 99.6 % to
  98.7 %. (Corrected on 2026-12-14: this entry first said 86.2 % and 91.1 % for the two baselines and a
  collapsed seed on both sides of Brunswick. Those were runs a time limit had cut short, see above.)
- Second cause, in the routes: fastest paths between random border edges turn around inside the network; 1,766
  of 28,641 random routes did. A turning vehicle waits in a lane and blocks it. Without them: MAE 17.5 to 12.3,
  teleports 946 to 160, collisions 398 to 22. Leaving out routes that come back on the other side of a road
  after going around a block as well changed nothing (12.9).

### 2026-12-12 A junction taken apart by a guard collides; a build status went unseen

- Symptom, Hamburg morning peak: 250 junction collisions at one place (Dammtor, node 266197514) and 119 at
  another. The join rules had found each as one junction (17 and 33 nodes), and a guard dropped it again: the
  series check at the first, the turn-restriction check at the second. The centre stayed unsignalised nodes with
  0.2 m edges between them, the signals at the stop lines around it.
- Fix: a join the series check or the restriction check cannot settle stays and is reported. A node that only the
  join reaches over an edge too short for a car (a road that leaves the junction and comes straight back) is
  taken in as well: left out, it stopped five probe vehicles for good on Brunswick.
- Decided by: Hamburg collisions 373 to 7; same trips on the 16 cases, three seeds: Brunswick 96.8 to 99.0 %,
  none lower beyond seed noise; join recall up (Dublin 0.79 to 0.89, Turin 0.71 to 0.88), precision down (Dublin
  0.89 to 0.83, Turin 0.37 to 0.33); the cycle gate passes on all.
- Found on the way: since the actuated programs, Brunswick's build ended `fail` and nobody saw it, because the
  comparisons read networks and simulations, not the build status. Cutting the vehicle layer merges phases that
  became equal, and the check that the merged program still runs the same sequence knew fixed-time phases only.
  It now accepts phases with minDur and maxDur. Read `status` and `gate_status` of every case after a build change.

### 2026-12-11 One junction per real intersection

- Symptom: ASTRA built signal junctions 9-17 m across (human networks: 17-42 m at the median, 28-74 m at the 90th
  percentile) and left 5-207 edges shorter than 7.5 m between two signalised junctions per case (human: 0-3, with 14
  on Brunswick and 46 on Dublin). One Hamburg junction was six signalised nodes with 0.2 m edges between them and
  7 s of green in 90 s for a five-lane approach.
- Cause: the rules fixed the controllers first and made the joins follow them, then dropped joins by three checks
  that interacted: a controller reached to a junction 30 m away, a join may not split a controller, and the widened
  group exceeded the 30/40 m span. A kept join was dropped again when its controller stood in series with a
  neighbouring signal, although the trap existed without the join too.
- Fix: nodes linked by an edge that holds no car (under 7.5 m) are one junction, up to 75 m across; two signals that
  close are one signal; a signal beside an unsignalised junction stays apart; a controller reaches 25 m.
- Decided by: short edges between signal junctions Hanover 41 to 11, Brunswick 80 to 45, InTAS 44 to 16; join recall
  up 3-12 points, precision down 2-5; same trips over ten seeds: InTAS 78.5 to 93.7 % arrived, median teleports down
  on every case; Dublin 94.8 to 98.2 %, Turin 83.0 to 93.2 % on three seeds. No case got worse.
- A group wider than 75 m is cut at its longest links instead of being left apart as a whole (Hamburg: 41 to 33
  short edges between signal junctions; the seven exam cases checked barely move).
- Tried and dropped: allowing one unsignalised approach at a signal centre (Hanover 99.9 to 88.5 % arrived);
  keeping every join the series check wanted to drop (no gain over ten seeds, Dublin 2-3 points lower).

### 2026-12-10 Actuated signal programs

- Ten of the fifteen signalised human networks use actuated programs; ASTRA wrote fixed-time ones.
- Every build writes actuated programs now. The last compile step of the build did not carry the option and
  silently turned them back to fixed-time: check the finished network, not the command line.
- Same trips: mean time loss of arrived trips 492 s to 414 s (human networks 412 s); arrivals mixed and within seed
  noise.

### 2026-12-10 A join that loses a mandatory turn was dropped

- Symptom: Bad Hersfeld, the four centre nodes of a large signalised junction stayed four unsignalised junctions;
  67 % of the same trips arrived (human network 93 %).
- Cause: joining them makes an `only_straight_on` restriction through the nodes impossible to state, and the build
  dropped such joins.
- Fix: keep the join and list the restriction in the report. Bad Hersfeld 99 % arrived; mean over 16 cases 94.1 to
  96.4 %.

### 2026-12-10 Detector error on the fitted sample

- Plain routeSampler fit, Hamburg night (240 quarter hours, mean count 19): MAE 2.95 vehicles per bin, because
  vehicles reach their detector later than the interval they were fitted for.
- Moving each vehicle's departure by its measured lag: 1.70. Choosing route and departure time against simulated
  travel times (`fit_method: dynamic`): 0.74.
- This is in-sample. On another night the same detectors score 4.12 against a Poisson noise floor of 3.2; counting
  stations left out of the fit score 21.1, worse than guessing the mean of the others (15.0), because their traffic
  crosses no other counted point.

### 2026-12-10 A passenger-only build made a 612 s signal program

- Zurich built with `traffic_layers: passenger` joined 23 signals into one program; a night demand of 1,700
  vehicles an hour queued from minute 15.
- The cycle guard runs only in the multimodal build. Build with `passenger,bicycle,pedestrian` and use the vehicle
  layer. Fixed on 2026-12-16, see above: a passenger-only request now takes this path.

### 2026-12-08 Driving side depended on an Overpass request

- A build with a frozen OSM file still asked Overpass for the country; four 502 answers built Dublin M50 right-hand.
- The side now comes from bundled Natural Earth country boundaries; only areas within about 5 km of a left/right
  border ask Overpass.

### 2026-12-03 Two builds of the same input differ

- netconvert's `--tls.join` output depends on memory addresses: Brunswick gave 12 different joined signal sets in
  38 runs. `setarch -R` or dropping `--tls.join` makes it deterministic. Not fixed upstream; expect a few joined
  programs to differ between builds and do not compare signal sets byte for byte.
- netconvert also crashes at random on inputs that build at other times (about 4 % on Brunswick); the build retries.

## Measures that proved useful

- Edges under 7.5 m between two signalised junctions, signal junction diameter, phases per program: structural, no
  seed noise, and the human networks give the target.
- Share of signalised lanes on 50 km/h roads with less than 20 % green: ASTRA 0-7 %, human networks 0-5 % (Hanover
  20 %), plain netconvert 11-42 %.
- Measured peak flow against lanes x 1800 x green share at the next signal: finds the junction a count cannot pass.
- Arrived share alone separates little: most cases sit at 100 %.
