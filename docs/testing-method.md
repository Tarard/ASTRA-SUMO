# How a Change Is Tested

A change to ASTRA is kept because a test it could have failed says so, not because one number got better. This page
says which tests there are, in which order, and what each can and cannot show. The results are in the
[experiment log](experiment-log.md); [the project history](project-history.md) shows how the method came about.

## The tests

| Test | Question | How | Cannot show |
|---|---|---|---|
| Exam on hand-made networks | Does a build rule harm other cities? | ASTRA rebuilds published networks that people cleaned by hand (16 in the last round), each from the map of its date; the same random trips are moved onto both networks; ten seeds, paired with the build before the change | That the network is right, or a gain: most cases are at 100 %, congested ones move by one to three points between seeds |
| Fault count against the city's data | Did the rule repair what it says? | Lanes and turns per approach against the city's lane table and OpenStreetMap's tags, before and after | Traffic. The table has errors of its own: trust two sources that agree, not one |
| Stations given to the twin | Can the network carry the counted traffic? | Share of counted vehicles that came onto their section, five seeds | Closeness to reality: a calibrator holds these counts |
| Independent sections | Is traffic right where the twin was not told? | `astra twin report`: sections that share no measurement and no road with an input | Other places than these |
| Stations left out in turn | The same, where a city has only stations | `holdout_rotation`: five folds, whole corridors together | Small side roads: stations stand on main roads, so the error there is larger |
| Another day | Does it hang on one day's counts? | Same settings on another comparable day | Other places |
| Another city | Does it carry over? | One setting for all cities | |
| Clean city | Does the finished method hold where nobody has looked? | One reading, by a rule written before it | Anything after the first reading |
| End-to-end walk | Can a new user's agent do it from the documentation alone? | A city the project has not used; every obstacle is written down | Accuracy |

## The yardsticks

Every error stands beside three others on the same places and hours:

- **a guess without a simulation**: the stations' mean flow per lane, by road class and over all roads. A twin that is no
  better than this adds nothing there;
- **real days**: how far comparable real days are from each other, from four days on as a band;
- **the version before the change**, paired by seed.

A fixed limit is no yardstick. In December 2026 a real day met the common "GEH below 5" in 82.5 % of the hours at the Hamburg
stations and in 72.4 % at the Paris ones (6 to 20 h), below the usual 85 %.

## The rules

1. **Write the test down first**: the data, the measure, what counts as passed, and what will be left out.
2. **Choose on one set, judge on another.** Weights and variants are chosen on left-out stations. The independent sections
   are read once per candidate, the clean city once at all.
3. **Look for leaks.** A lane beside a station, or a volume map made from the same counters, is not independent. The
   whole corridor of a left-out station is left out of every input.
4. **One change at a time**, with the same seeds. One seed is a hint: five for a twin, ten for the exam.
5. **Give the interval over places, not only over seeds.** Seeds move the Hamburg error by about 2 points, the choice of
   junctions by about 17.
6. **A tuned number is not a result.** A solver must have converged, or its step count is one more setting.
7. **Name all tests**, also the ones that failed. A gain in one of three is reported as one of three.
8. **Someone else checks**: another session, or another vendor's model, that knows the facts and not the hoped-for answer.
9. **Withdraw in the open.** A number that turns out wrong stays in the log with the reason.

## What this has caught

| Looked good | What the next test said |
|---|---|
| A skill of 0.62 at held-out lanes | It compared single lanes with whole roads; with a guess per lane it is about -0.07 |
| Station error 9.8 to 2.2 vehicles with the city's lane data | At 56 independent sections the hourly error moved from 65.4 to 64.5 % only |
| Volume twin 39.0 % against a guess of 55.6 % | No lead at left-out Hamburg stations; in Paris 80.2 % against 39.8 % |
| Lane counts corrected from aerial photos: 14 of 14 right | With the rule fixed beforehand on 238 new approaches: 8 repaired, 6 spoilt |
| A volume map as prior: 25.6 % | Solver not converged and the map knew the left-out roads; without both, no gain |
| Longer greens against the morning jam | Gridlock at 07:30 to 07:45 instead of 07:45 |
