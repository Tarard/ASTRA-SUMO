# Control: the same Hamburg case without ASTRA, 2026-12-15

Two agents, independent of each other, were given the task in `TASK.md`: the same area, day and count tables as
the Hamburg detector twin (22 counted stations, 1 December 2026, 15-minute counts), Eclipse SUMO 1.27.1 with all
its tools and documentation, and no access to ASTRA's code, documentation or skills. Budget four hours each.
Their deliverables were then run with seeds 1, 2 and 3 by one script (`score.py`) that also checks that every
induction loop lies within 30 m of its station.

| | control A | control B | ASTRA (`astra twin build`), seed 1 | hand-built network, same twin, seed 1 |
|---|---|---|---|---|
| MAE per station and 15 minutes | 2.10 to 2.12 | 0.78 to 0.79 | 5.2 | 8.4 |
| intervals with GEH < 5 | 100 % | 100 % | 96.0 % | 93.7 % |
| teleports / collisions in the day | 0 / 0 | 0 / 0 | 1,166 / 36 | 4,985 / 3,824 |
| mean route length of a vehicle | 525 m | 95 m | 1,810 m | 1,660 m |
| mean trip duration | 60 s | 8 s | 5.6 min | 7.7 min |
| edges that carry traffic / edges open to cars | 190 / 2,754 | 25 / 2,738 | 2,559 / 5,525 | 497 / 607 |
| wall time of the agent | 2 h 18 min | 1 h 37 min | 74 min (independent rerun, three seeds and variants) | |

The ASTRA and hand-built columns are the runs `big26r-j0-s1` and `human-j0-s1` of the developing session
(manifest values; edges with traffic counted from the routes of the calibrators).

## What it shows

- Agreement at the counted sections alone does not show that an area is modelled. Both control agents reached a
  lower error than ASTRA by letting each vehicle exist only near its counting station: control B inserts a
  vehicle on the counted edge and removes it at the end of that edge; control A uses chains of about 150 m
  before and 300 m after it. Streets without a station carry no traffic. Both say so in their notes.
- Both agents first tried demand that crosses the network and both report that it gridlocked on the network and
  signal programs netconvert derives from OpenStreetMap (control A: 1,466 teleports by about 07:50, more than
  10,000 per peak window on a second network; control B: 263 to 1,983 teleports before 09:00 on three network
  variants; Webster programs and a hand-written protected phase did not cure it). Neither delivered a day-long
  simulation with vehicles crossing the area.
- With ASTRA the vehicles cross the network (mean route 1.8 km on 2,559 edges) and the day completes.

## Limits

Two agents of one model family, one city, one day; this is two attempts, not a sample. The task sheet named the
count error as the score and did not require routes through the network, which is why both agents chose short
routes; a task sheet that requires them would be the sharper test. The control agents' intermediate gridlock
numbers are their own reports and were not rerun. The ASTRA column is one seed here; its five-seed values are in
the repository README.

## Files

`TASK.md` (the task as given), `run-a/` and `run-b/` (each agent's `NOTES.md`, `run.sumocfg`,
`detectors.add.xml`, SHA-256 of its network and route file, which are not stored), `score.py`, `score-a.json`,
`score-b.json`.

Counts: Freie und Hansestadt Hamburg, Datenlizenz Deutschland Namensnennung 2.0. Networks: © OpenStreetMap
contributors, ODbL.
