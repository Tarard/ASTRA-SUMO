# Find the open data of a city

Use this page when the user names a city or a box and no data, or asks what a twin of a place could be based on. You
search, ASTRA reads tables: every table below can come from an ASTRA source command or be written by you from what a
city publishes. The result is an inventory the user can check, before anything is built.

## 1. Fix the place and the day

`astra place resolve "<place>" --json` gives a candidate box; confirm it with the user when the name is ambiguous. Ask
which day matters. Several sources are kept for days or weeks only, so the day decides what can still be fetched.

## 2. Look for these tables, in this order

| Data | Table | ASTRA source command | Elsewhere, search for |
|---|---|---|---|
| Streets | OSM, fetched by `astra build` | any place | nothing to do |
| Counts per section and hour or finer, one full day | `detectors.csv`, `counts.csv` | `astra source hamburg`, `astra source paris`, `astra source zurich` | "traffic counts", "Verkehrszählung", "comptage routier" on the portals of the city, the region and the state |
| A second comparable day of the same counters | same tables | same commands | same source, same weekday, no holiday |
| Daily volumes of roads without a counter | road-volume table (`$astra-calibrate`, "Daily road volumes") | `astra source hamburg-volumes` | "AADT", "DTV", "TMJA", "traffic volume map", noise maps |
| Where trips begin and end | `trip-ends.csv` | `astra source osm-trip-ends` (any city), `astra source population` (Germany, France) | census population grid |
| Lanes and turns at junctions | `movements.csv` (`$astra-build`) | `astra source hamburg-lanes` | "MAP message", "lane geometry", "traffic lights" |
| Signal states of that day | `signal-states.csv` | `astra source hamburg-signals` | "SPaT", "signal phase", SensorThings services |
| Aerial photo, 0.2 m or finer | an image service for `astra review junctions` | none | "orthophoto WMS" of the state survey |

Look on the city's own portal first, then the state's and the national one, then a research archive. Portal search is
often literal: try the local word and the English one. Open the data itself, not only its description.

## 3. Check each source before you list it

- **Content**: read some rows inside the box. Count the sections there, not in the whole city.
- **Unit**: vehicles or bicycles, one lane or a road, one direction or the sum of both. A volume at a road is often the
  sum; compare it with a counter on the same road.
- **Time**: interval length, local time or UTC, whether a time stamp marks the begin or the end, what a gap looks like.
- **Measured or modelled**: a volume map usually comes from a traffic model that has seen the counters.
- **Same sensor twice**: yearly means, junction counts and regional collections often repeat the city's permanent
  counters. Compare ids and positions. Such a table adds nothing beside the counters and must not serve as a check.
- **Kept how long**: fetch at once what the service will drop.
- **Licence**: name and link as the publisher states them. Without a stated licence, list the source as not usable
  until the user has cleared it.

## 4. Say what the data allows

Take the lowest row whose data is missing; the twin stands on the row above it.

| With | the twin can | It cannot |
|---|---|---|
| streets only | show a network and invented traffic | say anything about the real traffic |
| + counts of a day | carry the counted flow at the counters | know the roads between them; expect large errors there |
| + volumes and trip ends for other roads | spread traffic by evidence instead of by guess | prove those roads: they were an input |
| + lanes and signal states of the day | approach queues and delays at junctions that have them | go beyond the junctions covered |

How close a twin is comes from `astra twin report` on sections left out of the fit, never from this table. With fewer
than about ten counted sections little can be left out: say so.

## 5. Write the inventory

One file, `outputs/<run-name>/data-inventory.md`, with the box, the day, the date of the search and one row per source:
what it is, link, sections inside the box, interval and period, measured or modelled, sensors shared with another row,
licence, and `ready` (an ASTRA command or a finished table), `needs a table` (name the columns that are missing) or
`not usable` (why). Below it: the row of section 4 the place reaches, the one source that would help most, and what
was searched without a result, with the words used. Not found is a result; do not fill a gap with a guess. Then ask
the user for data the city holds but does not publish.
