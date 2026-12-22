# Find the open data of a city

Use this page when the user names a city or a box and no data, or asks what a twin of a place could be based on. You
search, ASTRA reads tables: every table below can come from an ASTRA source command or be written by you from what a
city publishes. Table formats are in `$astra-calibrate`: the bullets on `detectors.csv`, `counts.csv`, daily road volumes
and trip ends. The result is an inventory the user can check, before anything is built.

## 1. Fix the place and the day

`astra place resolve "<place>" --json` gives a candidate box; confirm it with the user when the name is ambiguous. For a
first twin take about 2 to 3 km a side; when you make the box smaller or larger than the place, say so in the inventory. Ask
which day matters. Several sources are kept for days or weeks only, so the day decides what can still be fetched.

## 2. Look for these tables, in this order

Stop looking for a kind of data once one good source covers the box. Collect the local words first (Spanish: "aforos de
tráfico", "intensidad de tráfico", "IMD" for the yearly daily mean, "semáforos", "ortofoto").

| Data | Table | ASTRA source command | Elsewhere, search for |
|---|---|---|---|
| Streets | OSM, fetched by `astra build` | any place | nothing to do |
| Counts per section and hour or finer, one full day | `detectors.csv`, `counts.csv` | `astra source hamburg`, `astra source paris`, `astra source zurich` | "traffic counts", "Verkehrszählung", "comptage routier" on the portals of the city, the region and the state |
| A second comparable day of the same counters | same tables | same commands | same source, same weekday, no holiday |
| Daily volumes of roads without a counter | road-volume table (`$astra-calibrate`, "Daily road volumes") | `astra source hamburg-volumes` | "AADT", "DTV", "TMJA", "traffic volume map"; short radar campaigns; noise, climate and planning maps |
| Where trips begin and end | `trip-ends.csv` | `astra source osm-trip-ends` (any city), `astra source population` (Germany, France) | residents and jobs per grid cell or block, floor area per block. No command reads this table yet: collect it only when the user asks for it |
| Lanes and turns at junctions | `movements.csv` (`$astra-build`) | `astra source hamburg-lanes` | "MAP message", "lane geometry", "traffic lights" |
| Number of lanes per street | none: a check of the network's lane counts, it does not say where lanes lead | none | "lanes", "carriles", "Fahrstreifen", "voies" |
| Signal states of that day | `signal-states.csv` | `astra source hamburg-signals` | "SPaT", "signal phase", SensorThings services |
| Aerial photo, 0.2 m or finer | an image service for `astra review junctions` | none | "orthophoto WMS" of the state or national survey; request one 100 x 100 m image and look at it |

Look on the city's own portal first, then the state's and the national one; a national road agency can count inside towns
too. Portal search is often literal: try the local word and the English one. Many portals
run CKAN: `<portal>/api/3/action/package_search?q=<word>` lists titles, licences and files at once. Many cities have a second catalogue for geodata (geoportal, WFS, STAC): list all its
titles and read them, because volumes hide in layers made for another purpose. Open the data itself, not only its
description. Check the size first and ask for the box, not the whole file. A source that needs a key or an account is
`not usable` until the user has one.

## 3. Check each source before you list it

- **Content**: write a small script that prints totals for the box (rows, missing values, zeros, first and last stamp, the
  day's total per station) and read those, not the rows. Take the table of locations that belongs to the day: some cities
  publish it anew each month. A section is one direction of one station with all its lanes added; count
  stations and sections in the box, not in the whole city.
- **Unit**: vehicles or bicycles, one lane or a road, one direction or the sum of both. A volume at a road is often the
  sum; compare it with a counter on the same road. A value every 15 minutes can be a rate per hour (Madrid): read the
  format notes to the end, and check that a day's total suits the road. `counts.csv` takes whole vehicles: when a rate gives
  fractions, round the running total and take differences, so that the day's total stays.
- **Direction**: a heading, a compass word or only a place name? Take the axis from the street and the side from the
  word. Write the reading down as open: the test needs a network. Right after `astra build`, bind the sections twice with
  `astra calibrate map-detectors`, as read and with every heading turned round: as read, clearly more must bind. A label can contradict the carriageway its counter stands on; leave
  such a section out.
- **Time**: interval length, local time or UTC, whether a time stamp marks the begin or the end. When nothing says it,
  the first and last stamp of a file are a hint, not proof: write down that it is open.
- **Gaps**: no row, an empty value or a negative value is unknown, never zero. A long run of zeros can be a failed sensor, a
  closed road or a quiet night on a small street; the data often cannot tell, so list it. A quality flag helps only when
  it differs between rows.
- **The day itself**: count the stations of the chosen local day and of three other days with the same weekday. When
  the day has fewer, or a station reads zero all day, propose another day. Ask by the local day: a request in UTC takes
  in an hour of the next day and can hide a gap.
- **Measured or modelled**: a volume map usually comes from a traffic model that was calibrated on the counters. Look for
  the model's description. When such a map goes into the fit, a counter left out is no clean test unless the map's
  segments around it are left out too.
- **Same sensor twice**: yearly means, junction counts and regional collections often repeat the city's permanent
  counters. Compare ids and positions. Such a table adds nothing beside the counters and must not serve as a check.
  Two ids on one road are not always the same sensor: compare their series before you drop or add one.
- **Kept how long, complete how late**: fetch at once what the service will drop; the last days can still be incomplete.
- **Licence**: name and link as the publisher states them. Without a stated licence, list the source as not usable
  until the user has cleared it.

Two cases when you write a volume table: for a volume against the drawing direction, reverse the geometry and write
`along`; when only classes are published ("5,001 to 7,500"), write the middle and name the class in `source`, and leave
out an open top class. Counts of a few days are `measured`: name the dates in `source`.

## 4. Say what the data allows

Read from the top and stop at the first row whose data is missing: the place reaches the row above. Data that exists but
still needs a table counts; say which tables are to be written.

| With | the twin can | It cannot |
|---|---|---|
| streets only | show a network and invented traffic | say anything about the real traffic |
| + counts of a day | try to carry the counted flow at the counters; a dense centre can jam, which the data does not decide | know the roads between them; expect large errors there |
| + volumes of other roads (trip ends exist for any city and do not reach this row alone) | spread traffic by evidence instead of by guess | prove those roads: they were an input |
| + lanes and signal states of the day | approach queues and delays at junctions that have them | go beyond the junctions covered |

How close a twin is comes from `astra twin report` on sections left out of the fit, never from this table. With fewer
than about ten counted sections little can be left out: say so. With many sections a whole rotation takes long: run one
fold first and look at it.

## 5. Write the inventory

One file, `outputs/<run-name>/data-inventory.md`, with the box, the day, the date of the search and one row per source:
what it is, link, whether you opened the data or only read about it, stations and sections inside the box, interval and period, measured or modelled, sensors shared with another row,
licence, and `ready` (an ASTRA command or a finished table), `needs a table` (name the columns that are missing) or
`not usable` (why). Below it: the row of section 4 the place reaches, the one source that would help most, and what
was searched without a result, with the words used. Not found is a result; do not fill a gap with a guess. Then ask
the user for data the city holds but does not publish.
