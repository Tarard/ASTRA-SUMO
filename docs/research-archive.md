# ASTRA research conclusions archived in `research-archive-2026-12`

This document records the conclusions of the research work that is being removed from the main branch of
ASTRA-SUMO when the project is reduced to one product line (OpenStreetMap data, a reviewable SUMO network, and a
digital twin fitted to detector counts). The material itself stays in the git tag `research-archive-2026-12`
(commit `16515a35`). Every path below is a path inside that tag, not on the main branch. For each line of work
the document says what was tried, what came out, and where the material is.

How to read it:

- Every number is quoted from the file named in parentheses after it. Nothing was rerun for this document; no
  test, simulation or build was executed.
- Many sources are written in Chinese or German-English mixed notes; their statements are given here in English.
- Most results are machine-side or diagnostic. Where a source says a result is not validated, is being
  revalidated, was rejected or was superseded, that wording is kept.
- The research index of the tag (`docs/research/README.md`) and the development-history index
  (`docs/development-history/README.md`) say that these documents describe a past state and do not override
  `README.md` or `docs/architecture.md`.
- Section 14 lists what the sources say the product adopted. Section 15 lists what could not be verified.

Contents:

1. Corridor contracts, audit benchmarks and the held-out corridor blind review
2. Ingolstadt teacher corridor, human-cleaning curriculum and teacher-guided junction repair
3. Teacher-free signal discovery, materialization and topology discrimination
4. Standard NEMA phase binding and standard small networks (XS-1, XS-2)
5. Intersection, road-arm and signal-device classification
6. Official road data conflation and lane stitching (`road_network`)
7. Hamburg Am Sandtorkai corridor reconstruction and detector replay
8. Hamburg Ring 1 / Binnenalster count calibration experiments
9. Twin profiler (M1 to M4) and the Ring 1 fragility check
10. Network construction and scoped-edit preservation experiments
11. NetEdit session automation and background review
12. Public reference corpus
13. Surveys and design proposals (2026-11)
14. What the product keeps from this work
15. Not verified or left out

---

## 1. Corridor contracts, audit benchmarks and the held-out corridor blind review

### What was tried

The "corridor human-modeling" study tried to define when a machine-made network edit may be accepted without a
person, when it needs review, and when it must be blocked. It built a stable semantic graph of a `.net.xml`
(physical cells, boundary ports, movements, internal paths, request/foes, signal groups), an exact
source-to-candidate diff, a code-native Connection Mode audit and a conflict graph computed independently of
SUMO's own request/foes. Those auditors were tested on pre-registered benchmarks: single injected faults, pairs
of faults, out-of-domain cases and frozen SUMO 1.27.1 reference scenarios. A held-out corpus of 30 real OSM
corridors in six cities was then frozen and packaged for a double-blind human review with a third adjudicator.
The research plan has eight stages (0 to 7); the work reached the machine half of stage 1.

A separate, earlier slice is the four-scenario "corridor contract": a candidate is promoted only through a
persisted chain of edit ledger, plain-XML plan, netconvert report, source/candidate hashes, review overlay and
runtime gates, with three tiers (automatic-safe, review-required, blocked).

### What came out

State: the research index calls the study "dormant" (`docs/research/README.md`). The machine milestone
"Stage 1-M REVIEW_READY" is closed; the human milestone "Stage 1-H" was never started, so no precision, recall,
reviewer agreement or review time exists (`docs/torii-corridor-human-modeling-implementation-status.md`,
`docs/stage1-machine-review-ready-plan.md`). Stages 2 to 7 are not complete, and both status pages say that
automatic cleaning of an arbitrary city must not be claimed.

Benchmarks, all machine-side (`docs/torii-corridor-research-implementation-status.md`):

- Synthetic single-fault matrix: 23 fault families, 23 of 23 cases met the pre-registered expectation (16 must
  be detected, 7 must abstain).
- Composite faults: 10 of 10 two-fault cases, 20 of 20 component faults, 22 of 22 gold observations. One frozen
  negative control shows a wrong phase-state shape masking a protected rail conflict.
- Out-of-domain matrix (16 cases): OOD recall 12/12, in-domain acceptance 4/4, overconfidence 0, false OOD 0.
  The source says this is a synthetic applicability regression, not a real-world OOD rate.
- SUMO 1.27.1 reference scenarios: 9/9 double netconvert builds consistent, 9/9 semantic replays consistent,
  9/9 SUMO load, 0 structural Connection Mode findings. They are parser and fail-closed regressions, not teacher
  networks.
- Ingolstadt read-only run (2026-07-14): 914 canonical movements, 1,846 endpoint samples, calibrated endpoint
  tolerance 0.02 m, 219 controlled connections all modelled, 0 confirmed protected-green conflicts, 1 potential
  lane-envelope review. Result `review`, promotion `blocked`; the source says this is not a cleaning success.

Held-out corpus (`docs/torii-corridor-human-modeling-implementation-status.md`):

- 30 corridors: Berlin, Amsterdam, Paris, London, Melbourne and Sydney, 5 each, from BBBike OSM extracts.
- First full machine run: 27 corridors completed, 3 blocked at the double-netconvert replay gate. Machine labels
  were 0 acceptable, 2 ambiguous, 28 defect; SUMO load 22 pass / 5 fail / 3 not run; routeability 14 pass /
  13 fail / 3 not run. These are machine labels, not human labels.
- The 3 replay failures were real nondeterminism, not formatting. Two came from roundabout grouping in
  `NBEdgeCont::extractRoundabouts()` (pointer-ordered set); one junction in London changed between
  `right_before_left` and `priority`. `--seed 42` did not fix the London case. A deterministic PlainXML probe
  worked for Melbourne only and produced 141,141 stable entity deltas against the one-step network, so it was
  not adopted as a repair.
- Corrected rerun: Connection Mode 26 fail / 1 review-required / 3 not run, with 354 structural failures
  (335 `path_endpoint_gap`, 17 `controller_logic_missing`, 2 `internal_path_mode_permission_empty`) and 19,513
  review findings.
- Pedestrian modelling runs: 4,529 previously unsupported controlled pedestrian links were mapped;
  `protected_green_movement_conflict` rose from 1,465 to 2,500 (machine findings, not confirmed defects). After
  the uncontrolled-crossing run 18,311 of 18,313 crossing edges were modelled; 34,493 confirmed and 53,930
  potential pedestrian-vehicle conflicts stay in right-of-way review.
- Final Stage 1-M freeze, after three pre-registered replacement corridors: 30/30 pipeline pass and 30/30
  normalized semantic replay pass; 1,404 artifacts in the machine manifest. All 30 corridor-level machine labels
  are `defect` and all 30 are `out-of-domain`. Census `PCB-459`: 438 runtime-special controllers, 21 ordinary
  programs truly absent, 0 ambiguous. Witness census: 102,398 atomic witnesses (39,725 confirmed, 62,673
  potential) in 98,041 clusters at 15,878 sites, with no lost or duplicated witness. 3 stable pedestrian coverage
  gaps (Paris Porte Maillot 2, London Liverpool Street 1).
- Blind-review package v2-R2: 30 corridor packages and 384 review units (240 conflict sites, 120 negative pairs,
  21 hard controlled bindings, 3 coverage gaps); the formal package and an independent repeat have 892 files
  each with zero hash differences and zero label leakage.
- Pedestrian right-of-way experiment ROW-1: 15 cases, 12 runtime probes, 0 failed, 0 unsafe false pass. It does
  not claim field right of way.
- Gates at the end: `stage_1m_machine_review_ready_gate = pass`, `stage_1h_human_validation_gate = blocked`,
  `automatic_promotion_gate = blocked`.

The v1 blind-review protocol is frozen as a pilot: it has only 27 complete cases and no machine-acceptable
sample, so it cannot meet its own 30-case and AutoPrecision gates. Protocol v2 measures attention
precision/recall, agreement and review time only, and defers AutoPrecision to a future cohort of at least 600
prospective samples with a point estimate and one-sided 95 % Wilson lower bound of 0.99
(`docs/torii-corridor-human-modeling-implementation-status.md`, `docs/held-out-corridor-blind-review-protocol-v2.md`).

Four-scenario corridor contract (`docs/architecture-audit-2026-07-13.md`): four-way OSM sidewalk, official
pedestrian crossing, five-way bicycle and five-way ramp each passed 9 of 9 gates, and the source networks were
not modified. The same audit lists what it fixed (caller-supplied allowances removed from the public gate,
source/candidate identity enforced, stale outputs deleted before each run) and what it left: a function with
about 90 keyword arguments, a 12,800-line junction-rebuild module, no CI at that date. It states that the four
scenarios and one Ingolstadt junction do not show city-scale equivalence to a human model.

Sources disagree only in time order: `docs/torii-corridor-research-implementation-status.md` is marked as a
historical status page and is superseded by the two documents named above.

### Where it is in the tag

- Plans and status: `docs/torii-corridor-human-modeling-research-plan.md`,
  `docs/torii-corridor-human-modeling-implementation-status.md`,
  `docs/torii-corridor-research-implementation-status.md`, `docs/stage1-machine-review-ready-plan.md`,
  `docs/held-out-corridor-blind-review-protocol.md`, `docs/held-out-corridor-blind-review-protocol-v2.md`,
  `docs/architecture-audit-2026-07-13.md`, `docs/edit-specific-applicability.md`.
- Code: `plugins/astra-sumo/src/astra_sumo/corridor/` (canonicalizer, exact diff, conflict graph, benchmark
  runners, held-out corpus and review v1/v2/v2-R2, pedestrian ROW experiment, review compression, Stage 1
  freeze), `core/connection_mode_audit.py`, `core/corridor_edit_ledger.py`, `core/corridor_simplification.py`,
  `core/corridor_scope.py`, `core/candidate_contracts.py`, `core/map_review.py`.
- Scripts in `plugins/astra-sumo/scripts/`: `run_corridor_contract_regression.py`,
  `run_synthetic_fault_benchmark.py`, `run_composite_fault_benchmark.py`, `run_ood_benchmark.py`,
  `run_official_sumo_benchmark.py`, `run_pedestrian_row_experiment.py`, `build_held_out_corpus.py`,
  `freeze_held_out_corpus.py`, `build_held_out_corridor_evidence.py`, `build_held_out_review_package_v2_r2.py`,
  `freeze_held_out_review_v2.py`, `freeze_held_out_review_trial_v2_r2.py`,
  `freeze_held_out_replacement_execution_v2.py`, `evaluate_held_out_review.py`,
  `freeze_stage1_machine_review_ready.py`, `normalize_osm_plainxml.py` and the `export_*_schema.py` scripts.
- Schemas: `schemas/research/corridor/`. Tests: `tests/test_corridor_*.py`, `tests/test_held_out_*.py`.
- The documents point to `benchmarks/corridor_human_modeling_v1/` for the benchmark matrices and the frozen
  evidence files. That directory is not in the tag (see section 15).

---

## 2. Ingolstadt teacher corridor, human-cleaning curriculum and teacher-guided junction repair

### What was tried

The published, human-cleaned TUM Ingolstadt SUMO network was used as a "teacher": the same bounding box was
rebuilt from raw OSM and compared with the human network to learn which cleanup actions a person applied. The
work had three parts. A single-junction slice rebuilt one physical intersection from current OSM and compared it
with the teacher. A queue of teacher-guided junction rebuilds (`junction_rebuild`) tried to replay teacher
junctions into the OSM-derived network inside a declared scope and restore everything outside it. A protocol and
"curriculum" then turned 149 raw-versus-human cases into typed action contracts (`JOIN_CONFLICT_CORE`,
`KEEP_SEPARATE`, `KEEP_SEPARATE_SHARED_TLS`, `ABSTAIN`, plus bounded operations) with leakage-safe train and
held-out folds. The teacher was only ever a prior; Hamburg edits needed independent Hamburg evidence.

### What came out

- Single junction `267517510` (2026-07-13): after one bounded cleanup (removing the `tl`/`linkIndex` attributes
  of one pedestrian connection that was already uncontrolled) the candidate loaded in SUMO and completed 10/10
  trips with 0 collisions and 0 teleports. Teacher equivalence did not pass: internal-function counts and
  movement signatures still differed, so `teacher_transfer_status = review_required`
  (`docs/architecture-audit-2026-07-13.md`, `docs/architecture.md`).
- Whole same-bbox Connection Mode audit: 2,274 junctions, 13,169 direct movements, all internal paths
  structurally valid; 2,164 junctions pass, 110 need review, 0 structural failures (`docs/architecture.md`).
- Südliche Ringstraße replay: a plain-XML round trip re-applied sidewalk and bike-lane widths and produced 1,828
  outside-scope review regressions; type sanitization removed that class. The latest safe-default candidate had
  zero outside-scope regressions but remained blocked on 13 new target structural findings and 27 target review
  findings. A whole-group join of a shared controller was tried as an explicit experiment and rejected
  (`docs/architecture.md`, `docs/architecture-audit-2026-07-13.md`).
- Structure of the human network: 912 `cluster_*` junctions (619 join two source nodes, 75 join four); of 123
  active controllers, 121 control one physical junction and two control two separated junctions about 73 m and
  89 m apart (`docs/hamburg-digital-twin-development-log.md`, row 2026-07-20).
- Action contracts: of 149 cases, 29 are exact bounded conflict-core priors, 61 are source-identity reviews, 42
  are incomplete-source abstentions and 17 are unmatched abstentions. An earlier count of 77 positive joins was
  withdrawn as too broad because 48 candidates extended beyond the teacher core
  (`docs/hamburg-digital-twin-development-log.md`; `docs/ingolstadt-human-cleaning-teacher-protocol.md` states
  the "only the 29" rule).
- Curriculum v1: 29 positive joins, 61 review counterexamples, 59 blocked or unidentified; 123 train and 26
  held-out cases. After spatial registration was corrected (the two networks have different `netOffset`), 141 of
  149 cases register and old screenshot pairs with mismatched centres were invalidated
  (`docs/hamburg-digital-twin-development-log.md`, sections dated 2026-07-21).
- A safety defect was found in the older aggregation path: a `reference_matched` Ingolstadt case could be treated
  as a confirmed join in the target city even though the teacher contract blocked transfer (same log).
- The held-out evaluation of JOIN / KEEP_SEPARATE / ABSTAIN on Ingolstadt families is listed as the next step; no
  score for it is in the sources. It was never measured as far as the tag shows.

### Where it is in the tag

- Docs: `docs/ingolstadt-human-cleaning-teacher-protocol.md`, `docs/architecture.md` (sections "Ingolstadt
  Teacher-Corridor Slice" and "Code-Native Connection Mode Boundary"), `docs/architecture-audit-2026-07-13.md`,
  `docs/hamburg-digital-twin-development-log.md`.
- Code: `plugins/astra-sumo/src/astra_sumo/core/junction_rebuild/` (24 modules: scope, edge mapping, lane
  inputs, controller replay, parity, restoration, pedestrians, TLS, queue), `core/junction/` (aggregation, join
  definition, teacher model, boundary rebuild), `core/reference/` (reference scope, hierarchy, join audit,
  spatial registration), `core/tls/` (`tls_reference_cleanup.py`, ownership, replay), `core/road/`
  (`road_connectivity_teacher_model.py`), `core/teacher_corridor.py`, `core/ingolstadt_netedit_ab_evidence.py`,
  `core/osm_workflow/teacher_guided_section.py`, `core/osm_workflow/teacher_replay.py`,
  `core/osm_workflow/reference_sections.py`.
- Scripts: `run_ingolstadt_corridor_teacher.py`, `build_ingolstadt_netedit_ab_evidence.py`,
  `teacher_probe_connection_audit.py`, `teacher_probe_evidence_summary.py`.
- Example: `examples/02_one_prompt_osm_network/`.
- The curriculum output (`outputs/ingolstadt_teacher_curriculum_v1`) and the read-only estimator
  `external_micro_junction_audit.py` named in the log are not in the tag (section 15).

---

## 3. Teacher-free signal discovery, materialization and topology discrimination

### What was tried

Three milestones (v2, v3, v4) asked whether the tool can find and rebuild a small signalized intersection from a
frozen OSM bounding box with no teacher network, no caller-supplied seed, no reviewed scope and no expected
counts. v2 enumerates signal anchors, groups them into physical cells, derives movements by two independent
methods (OSM `turn:lanes` and geometric continuity) and writes a reversible candidate graph. v3 materializes one
pre-registered "merge the cell" candidate and audits it. v4 (experiment TTD-1) materializes three competing
hypotheses for the same cell, preserve split nodes with a shared controller (H_S), merge (H_M) and partial
control rebuild (H_P), under identical gates, without choosing a winner.

### What came out

All results are machine-side and review-only; automatic topology selection and promotion stay blocked in every
output.

- v2 discovery (`docs/teacher-free-osm-signal-discovery-v2.md`): XS1 four-way, 13 anchors to 2 cells, 4
  approaches, both methods give the same 12 movements. XS2 three-way, 12 anchors to 7 cells, 3 approaches; strict
  turn-lane evidence gives 6 movements and geometry gives 7, so disposition stays `review`. Pedestrian source
  census: XS1 has 7 signalized crossing records, all blocked for missing two-sided support paths; XS2 has 5, of
  which 2 are `review_ready`. The source says these are evidence-coverage results, not asserted defects.
- v3 materialization (`docs/teacher-free-materialization-v3.md`): XS1 went from 10 TLS junctions/controllers and
  32 controlled connections to one controller and 12 controlled movements; Connection Mode had 0 structural
  failures, the independent conflict audit 0 safety findings, the outside-scope diff 0 deltas, and 12/12
  vehicles arrived with 0 collisions and 0 teleports. State `review_ready`, not accepted. XS2 stopped before
  materialization with `movement_semantic_variants_disagree` and wrote no candidate, which is the intended
  negative control. A no-signal fixture returned `not_applicable`.
- v4 topology discrimination (`docs/teacher-free-topology-discrimination-v4.md`, verified 2026-07-16): on XS1,
  H_M and H_P passed all ten gates including 12/12 collision-free routes; H_S also completed 12/12 routes but its
  independent conflict result was `review`, so it was blocked. The tool did not choose between H_M and H_P. XS2
  again stopped before any candidate. On the paired/offset negative fixture, H_M and H_P were falsified before
  writing and only H_S passed; the source calls this executable evidence that the number of signal heads is not
  authority to merge. A clean rerun reproduced all hashes and verdicts.
- Limits stated by all three documents: no proof that merge is the real topology, no pedestrian completeness, no
  field timing, no generalization to arbitrary OSM morphology.
- On the real Am Sandtorkai snapshot the same discovery found 24 cells from 96 anchors; 2394 had one consistent
  suggestion, 2349 three overlapping interpretations and 2403 five, which produced abstention rather than a
  merge (`docs/hamburg-digital-twin-development-log.md`).

### Where it is in the tag

- Docs: `docs/teacher-free-osm-signal-discovery-v2.md`, `docs/teacher-free-materialization-v3.md`,
  `docs/teacher-free-topology-discrimination-v4.md`.
- Code: `plugins/astra-sumo/src/astra_sumo/intersection/` (`autodiscovery.py`, `hypothesis.py`,
  `physical_cell.py`, `movement_hypotheses.py`, `candidate_dag.py`, `cell_candidate_binding.py`,
  `pedestrian_facility.py`, `materialization_experiment.py`, `topology_discrimination_experiment.py`,
  `topology_evidence.py`, `osm_restrictions.py`), `core/teacher_free_discovery_workflow.py`,
  `core/teacher_free_materialization_workflow.py`, `core/teacher_free_topology_workflow.py`,
  `core/topology_variant_workflow.py`, `core/cell_movement_routeability.py`.
- Scripts: `run_teacher_free_discovery.py`, `run_teacher_free_materialization.py`,
  `verify_teacher_free_materialization_v3.py`, `verify_teacher_free_topology_v4.py`.
- Inputs: `examples/03_xs1_four_way_tls/`, `examples/04_xs2_three_way_tls/` (frozen OSM extracts and `golden/`).
  The verification reports themselves were written to `outputs/` and are not in the tag.

---

## 4. Standard NEMA phase binding and standard small networks (XS-1, XS-2)

### What was tried

A fail-closed stage assigns canonical NEMA movement phases to a standard three- or four-way signalized junction
after cleanup. It first proves the lane-level connection graph (Connection Mode), then writes a separate,
byte-minimal candidate with a rollback plan and runs netconvert round trip, SUMO load and routeability with
junction-collision checking. In the OSM workflow it runs in scan-only mode and never batch-promotes a controller.
The "standard small network v1" slice combined this with the teacher-free cell discovery on two real small
intersections, XS-1 and XS-2, and on SUMO reference scenarios.

### What came out

- Reference four-way and T junctions (SUMO 1.27.1): both passed Connection Mode, candidate validation, round
  trip, load and 12/12 routeability with 0 collisions and 0 teleports; the four-way bound phases 1 to 8, the
  three-way used phases 1/2/4/6 (`docs/architecture-audit-2026-07-13.md`).
- Ingolstadt same-bbox scan: 249 TLS owners, 24 three-way and 4 four-way layouts, strictly eligible 0. All 1,617
  request-bound paths are structurally valid; Connection Mode passes for 221 owners and marks 28
  `review_required`. So no real junction was promoted by this stage (`docs/architecture.md`,
  `docs/architecture-audit-2026-07-13.md`).
- XS-1: 11 fragment nodes closed into one physical cell, 12 movements agreed by both methods, the primary
  candidate had 12/12 internal paths and arrivals, 0 independent conflicts and 0 outside-scope deltas; the
  secondary NEMA candidate with phases 1 to 8 passed the same checks. Its timings are placeholders, not
  Ingolstadt field timing (`docs/standard-small-network-v1.md`).
- XS-2: 6 versus 7 movements between the two methods; the primary candidate passed with 7/7 arrivals, and the
  NEMA stage `abstained` because movement consensus was not closed. The source counts this as a policy pass, not
  a failure (`docs/standard-small-network-v1.md`).
- SUMO reference boundary: 9/9 scenarios pass; the official `NEMA_4arm` and grouped-signal-index scenarios are
  correctly `review_required` because they contain U-turns and shared left/through lanes
  (`docs/standard-small-network-v1.md`).
- Not claimed: that the XS-1 merge or NEMA binding was accepted by a person, that generic NEMA timing equals
  German field control, or that pedestrian, bicycle, ramp or rail repair is certified. The slice is
  "development-only" and promotion stays blocked.

### Where it is in the tag

- Docs: `docs/standard-small-network-v1.md`, `docs/architecture.md` (section "Standard NEMA Phase-Binding
  Boundary"), `docs/common-sumo-signal-control-failures.md`.
- Code: `plugins/astra-sumo/src/astra_sumo/core/standard_nema_binding.py`, `core/nema_topology_stage.py`,
  `core/xs1_workflow.py`, `core/topology_signal_rebuild.py`, `intersection/nema_reference.py`,
  `intersection/signalized_reference.py`, `corridor/standard_small_network_gate.py`.
- Scripts: `run_standard_small_network_gate.py`, `run_xs1_four_way.py`, `run_xs2_three_way.py`.
- Examples: `examples/01_signal_control_audit/`, `examples/03_xs1_four_way_tls/`, `examples/04_xs2_three_way_tls/`.

---

## 5. Intersection, road-arm and signal-device classification

### What was tried

Three read-only classifiers were designed to run before any network mutation. The intersection classifier
describes a junction as a composition of independent dimensions (arm count, angular form, carriageway
organization, channelization, cell structure, controller topology) plus a core graph, with familiar names such
as T3 or X4 only as derived aliases. The road-arm layer resolves, per arm, the official authority category, an
optional functional category, a neutral network role and the raw OSM class, and classifies connection
candidates between arms. The signal-device classifier describes a signal installation as a composition of legal
profile, audience, physical head, display components, signal group and controller behaviour, with a
Germany-first profile and OCIT decomposition.

### What came out

- These are designs with implementations and tests, not measured recognition results. No accuracy figure for any
  classifier is given in the sources.
- All three are classification-only: each emits `automatic_authorization = blocked` or keeps
  `automatic_promotion_gate = blocked`, and none may join nodes, emit a connection or bind a controller
  (`docs/intersection-classification.md`, `docs/road-arm-classification.md`,
  `docs/signal-device-classification.md`).
- The design rule that came out of the Hamburg work is that an OSM node, a physical conflict core, a SUMO
  junction owner and a signal controller are different objects and none of their counts may be inferred from
  another (`docs/intersection-classification.md`).
- Hamburg node 2394 is the worked example: official MAP evidence gives 25 lanes (11 motor-vehicle), 16
  connections (8 motor-vehicle movements), three reviewed arm groups and one controller domain; the five-owner
  layout stays a review candidate, and the classification says not to join stop-line node `3847369288` into the
  main core because it carries an independent official stop line about 6.25 m away
  (`docs/intersection-classification.md`). The older `composable_archetype` registry and the
  `sumo_hamburg_2394_archetype_classify` tool are described there as a legacy projection.
- The road-arm page states that an OSM `highway=*` value must not be treated as Hamburg's official functional
  class (`docs/road-arm-classification.md`).
- The signal-device page records a copyright boundary: RiLSA, DIN/EN and OCIT texts are cited by public metadata
  only and are not reproduced (`docs/signal-device-classification.md`). This document follows the same boundary.
- All three pages call themselves developer background for product commands (`astra intersection classify`,
  `astra signal classify`), so this line is partly product rather than research.

### Where it is in the tag

- Docs: `docs/intersection-classification.md`, `docs/road-arm-classification.md`,
  `docs/signal-device-classification.md`, `docs/osm-way-fragmentation.md`, `docs/road-hierarchy.md`.
- Code: `plugins/astra-sumo/src/astra_sumo/intersection/archetype_profile.py`,
  `intersection/composable_archetype.py`, `intersection/road_detail.py`, `intersection/road_sumo_binding.py`,
  `intersection/road_sumo_materialization_gate.py`, `intersection/infer_*.py`, `core/signal_device_profile.py`,
  `core/ocit_c.py`, `core/ocit_c_signal_devices.py`, `core/ocit_c_programs.py`, `core/road/road_hierarchy.py`.
- Schemas: `schemas/product/torii.signal-device-profile.v1.schema.json` and its inventory schema.
- Tests: `tests/intersection/`, `tests/test_composable_archetype.py`.

---

## 6. Official road data conflation and lane stitching (`road_network`)

### What was tried

The `road_network` package holds source-neutral road contracts and adapters for Hamburg official data: the
HH-SIB road inventory, the HVS main-road classification, official cross sections, engineering plans, OSM and
SUMO. On top of them it plans and materializes a splice between official road axes and the local official MAP
intersection cells, reconstructs continuous lanes between intersections from declared cross sections, and
checks a few road-design rules. The first Hamburg approach used these official sources as the generator of the
whole road geometry ("official-first"). Hamburg open data used here is published under
"Datenlizenz Deutschland Namensnennung 2.0" (attribution as recorded in
`benchmarks/hamburg_approach_reference_20261016_v1/README.md`: Freie und Hansestadt Hamburg, Landesbetrieb
Straßen, Brücken und Gewässer).

### What came out

- The official-first geometry was rejected. Candidate v26 on the validation corridor loaded, had zero structural
  connection failures and zero surface overlap, but generic Connection Mode reported 27 semantic findings; the
  NetEdit review then showed bent approach bundles, abrupt joins and oversized junction surfaces, and v26 was
  rejected as a topology and geometry candidate. The cause was traced to using local MAP cells and HH-SIB axes
  as a replacement road skeleton. The decision was to rebuild from OSM and use official data only as bounded
  semantic corrections (`docs/hamburg-digital-twin-development-log.md`, rows 2026-07-19 and 2026-07-20).
- The 27 findings were split into a fact ledger of 6 MAP-core, 5 merge-splice and 16 axis facts; none was
  independently promotable (same log).
- Cross sections: the official OGC API snapshot was complete (3,504/3,504 features, 287 station profiles) but
  describes generalized surfaces from a 2016 survey, so its claim status is `review_required` (same log).
- A first "official-topology promotion gate" prototype was rejected because it compared caller-reported values
  instead of deriving facts from the candidate (same log).
- Design-rule study: three width checks were written as plain functions (cycle-lane width, two-lane carriageway
  width, left-turn lane width). The page says they neither construct lanes nor certify a road and cover only
  fragments of the cited guidelines (`examples/05_hamburg_topology/design-rule-study.md`). The guideline values
  are in that file and are not repeated here.
- Continuous-lane reconstruction exists as a request format and workflow stage
  (`examples/05_hamburg_topology/continuous-lanes.md`); the September record shows it was first wired only into
  the construction-drawing branch, which contributed to a bridge-head error
  (`docs/development-history/ring1-road-continuity-and-calibration-2026-09-11.md`).
- No accuracy measurement of the conflation itself is given in the sources.

### Where it is in the tag

- Code: `plugins/astra-sumo/src/astra_sumo/road_network/` (`contracts.py`, `conflation.py`,
  `official_lane_stitch.py`, `official_lane_transition.py`, `official_splice_plan.py`,
  `official_splice_materializer.py`, `official_plainxml.py`, `continuous_lanes.py`, `continuous_lane_probes.py`,
  `engineering_topology.py`, `observed_lane_candidate.py`, `osm_road_chain.py`, `design_rules.py`,
  `design_review.py`, `rigid_vehicle_sweep.py`, `semantic_bridge.py`) and `road_network/adapters/`
  (`hamburg_hh_sib.py`, `hamburg_hvs.py`, `hamburg_cross_sections.py`, `engineering_plan.py`, `osm.py`,
  `sumo.py`). `matsim_network.py` and `matsim_sumo.py` are in the same package (not reviewed, section 15).
- Docs and examples: `examples/05_hamburg_topology/` (`README.md`, `construction-plan.md`,
  `continuous-lanes.md`, `design-rule-study.md`, `aerial-road-boundaries.md`, `road-use-review.md`),
  `docs/network-calibration.md`.
- Fixture: `tests/fixtures/hamburg_hh_sib_am_sandtorkai_2026-07-19.json`; tests `tests/test_hamburg_hvs.py`,
  `tests/test_hamburg_cross_sections.py`, `tests/test_continuous_lanes.py`, `tests/test_engineering_topology.py`.
- Script: `review_road_design_rules.py`.

---

## 7. Hamburg Am Sandtorkai corridor reconstruction and detector replay

### What was tried

The first Hamburg target was a three-intersection corridor on Am Sandtorkai (official nodes 2349, 2394, 2403).
The goal was to build it in SUMO, place virtual detectors at the official detector locations, replay official
signal control where same-window history exists, and reproduce the observed counts. Sources were official
MAP XML/KML lane geometry, OCIT-C signal data, TLD signal observations, infrared count streams, engineering
plans and aerial imagery, with OSM as the continuous road skeleton after the reset described in section 6. The
work ran as a staged, hash-bound workflow W0 to W5 (scope, topology, signal binding, counts and detector
binding, demand and replay, summary). Two other Hamburg corridors (`1923 -> 2363 -> 2150` and `5 -> 61 -> 148`)
served as validation fixtures only. Hamburg open data is used under "Datenlizenz Deutschland Namensnennung 2.0".

### What came out

The published state is a diagnostic replay, not a validated twin:
`docs/hamburg-digital-twin-evidence-summary.json` has `claim_status = "detector-constrained-diagnostic-replay"`
and `workflow_v2_eligibility.status = "blocked"`, with W2, the W3 inverse-problem diagnostic and W4 marked as
stale evidence against a newer W1 network hash.

Topology (`docs/hamburg-digital-twin-development-log.md`):

- 2349 and 2394: 21/21 official lanes and 16/16 vehicle movements bound, all 133 external lane geometries
  unchanged, SUMO load pass. Restoring five OSM approach segments that an earlier crop had removed changed the
  lane binding from three low-confidence lanes to 21/21. The log calls the sub-scope "two-of-three topology
  accepted", with all-red placeholder programs.
- 2403: a scoped repair changed six junction polygons and nothing else, taking 11 lane and 5 junction surface
  findings to zero. Two official engineering plans settled four motor lanes at the Brooktorkai stop line (the
  five-token OSM `turn:lanes` value was stale). Iteration 027 kept two separate conflict cores with 23/23
  boundary movements preserved and 23/23 smoke vehicles arriving. Signal controller ownership for 2403 stays
  `blocked` because no machine-bindable MAP/OCIT/TLD package is published for that node.
- On 2026-07-21 a scope reset "suspended every previous Hamburg W1 promotion claim"; the latest compact-core
  join was kept only as a negative sample. Later iterations 036 to 038 (2026-07-22) are diagnostic candidates:
  036 deletes two generated turnarounds at 2349; 037 absorbs four sub-metre edges at 2403 with an 18-to-18
  boundary movement inventory; 038 is a single-core probe that preserves 18 movements. All remain diagnostic for
  the same 2403 reason.
- The global `netconvert --junctions.minimal-shape` option was rejected because it changed all 133 external lane
  geometries.

Signals: 2349 binds 8/8 streams to 9/9 controlled connections and 2394 binds 8/8 to 13/13; a two-hour weekday
history has 16/16 initialized streams and 3,671 events. For Saturdays, five candidate windows were screened and
none had complete stream presence (best 8/16) (`docs/hamburg-digital-twin-development-log.md`,
`docs/development-history/hamburg-sandtorkai-execution-loop-2026-07-20.md`).

Detectors and demand:

- The count truth was switched from 5-minute field streams to processed 15-minute station streams; six
  directional station groups resolve to 15 unique physical fields, and all 60 selected 15-minute bins equal the
  sum of their 5-minute fields. Node 2349 has no published station stream
  (`docs/hamburg-digital-twin-development-log.md`).
- Route inference was written as an inverse problem. The edge-based matrix was 3 x 58 with rank 3 and nullity
  55; counts therefore identify aggregates of route classes, not trips or a unique OD matrix. Five routeSampler
  seeds all had zero deficit but different allocations (pairwise L1 distance 838 to 971), and their six-station
  MAE ranged from 15.50 to 17.96 vehicles per 15 minutes with signals switched off (same log).
- An empirical sensor-response matrix (6 x 58, rank 6, nullity 52) gave an integer solution of 2,677 vehicles
  matching all 60 station bins exactly (5,928 = 5,928). This was obtained with `--tls.all-off`; the evidence
  summary labels it "a TLS-all-off inverse-problem diagnostic, not a field-signal replay".
- With the two-node official signal history shifted onto the count window and a proxy controller at 2403, 59 of
  60 bins were exact (MAE 0.0167); with explicit speed factors for every vehicle all 60 were exact. The log calls
  this a cross-date signal sensitivity experiment, not a historical twin.
- An earlier state of the same workflow (W4 replay v12, 2026-07-20) was blocked by 160 teleports, with expected
  total 5,266 against measured 90 and MAE 49.77 under all-red placeholder programs
  (`docs/development-history/hamburg-sandtorkai-execution-loop-2026-07-20.md`). The later W4 v19b record in the
  evidence summary has 15 candidate routes, constraint match 1.0, 0 teleports, 0 collisions and promotion
  `blocked`.
- Detector binding on the named scope: the execution-loop record of 2026-07-20 has 8 of 19 fields passing the
  strict unique-lane gate and 11 withheld. The development log later reports binding improving from 5/19 to
  17/19 active once MAP lane identity was used; two fields at 2403 stayed blocked. Two pairs of fields at 2394
  share one MAP lane, which blocks E1/E2 materialization rather than summing them silently.

Validation corridors: `1923 -> 2363 -> 2150` reached 19/19 routeable movements and 19/19 signal bindings and "a
near-exact detector replay", which the log describes as a local detector-section twin rather than OD proof; it
was later blocked by the corridor type gate because its official sequence is F-LSA, K-LSA, F-LSA. On
`5 -> 61 -> 148` the materialized four-node join at node 5 introduced 18 target-surface findings and a
Connection Mode regression, and the same join made through NetEdit was rejected for an oversized junction polygon
(section 11).

### Where it is in the tag

- Docs: `docs/hamburg-digital-twin-development-log.md`, `docs/hamburg-digital-twin-evidence-summary.json`,
  `docs/hamburg-digital-twin-workflow.example.json`, `docs/hamburg-sandtorkai-case-notes.md`,
  `docs/development-history/hamburg-sandtorkai-execution-loop-2026-07-20.md`, `docs/network-aerial-review.md`,
  `plugins/astra-sumo/skills/astra-calibrate/references/hamburg-sandtorkai-digital-twin.md`.
- Code: `plugins/astra-sumo/src/astra_sumo/core/hamburg/` (75 modules). For this corridor:
  `hamburg_official*.py`, `hamburg_map_kml.py`, `hamburg_named_*.py`, `hamburg_2349_*`, `hamburg_2394_*`,
  `hamburg_compound_*`, `hamburg_corridor_*materializer.py`, `hamburg_mainline_scope_materializer.py`,
  `hamburg_aerial_*.py`, `hamburg_junctions/`, `hamburg_execution_workflow.py`, `hamburg_sensor_twin.py`,
  `hamburg_teacher_*.py`; also `core/official_tls_rebuild.py`, `core/official_tls_workflow.py`,
  `core/official_movement_composition.py`, `core/route_sensor_matrix.py`, `core/digital_twin*.py`,
  `core/detector_demand*.py`, `core/cached_detector_demand.py`, `core/aerial_curve_trace.py`,
  `core/image_registration.py`, and site presets in `plugins/astra-sumo/src/astra_sumo/data/sites/`.
- Scripts: `build_hamburg_official_intersection.py`, `build_hamburg_official_corridor_geometry.py`,
  `build_hamburg_compound_official_tls.py`, `build_hamburg_corridor_candidate.py`, `build_hamburg_named_*.py`,
  `freeze_hamburg_named_scope.py`, `freeze_hamburg_lsa_nodes.py`, `run_hamburg_execution_plan.py`,
  `build_cached_detector_demand.py`. The log also names `census_hamburg_signal_coverage.py`, which is not in the
  tag.
- Benchmarks: `benchmarks/hamburg_approach_reference_20261016_v1/`, `benchmarks/hamburg_loaded_links_20261018_v1/`,
  `benchmarks/hamburg_cohort_diagnosis_20261016_v1/`, `benchmarks/network_calibration_followup_20261016_v1/`
  (see section 10). The workflow artifacts under `artifacts/` and `outputs/` named in the summary are not in the
  tag.
- Example: `examples/05_hamburg_topology/`.

---

## 8. Hamburg Ring 1 / Binnenalster count calibration experiments

### What was tried

The second Hamburg case is the corridor shown in the README figures: five signalized junctions (LSA 104, 118,
119, 200, 535) on Ring 1 at the Binnenalster. The target was strict: exact integer agreement of native SUMO E1
`nVehContrib` counts with the official counts at 13 detector fields over ten 15-minute bins (130 values), plus a
52-value initialization hour, with every vehicle inserted and arrived and no collision or teleport. The 40
station values are sums of fields and add no independent information. Between 2026-10-20 and 2026-10-24 the work
ran 98 frozen experiment packages. They cover count-station binding, an offline demand pool, fixed OCIT-based
control, driver lane-hold assumptions, collision tracing, entry and exit route priors, spillback and signal
capacity diagnosis, corridor pruning, time-dependent OD estimation with SPSA, source-supported connection
repairs, and bounded departure-time and quantity feedback. Count data are Hamburg open data under
"Datenlizenz Deutschland Namensnennung 2.0".

### What came out

Headline state. The README of the tag says of this case: "Its count-calibration results are being revalidated.
No verified error value is published here" (`README.md`). The case page says calibration of the 130 values is
incomplete and that the best run is "a lower-residual model input, not a unique OD, field signal timing or a
finished calibration" (`docs/hamburg-readme-case.md`). The exact-fit target (MAE 0 and maximum error 0) was not
reached.

Withdrawn and historical claims:

- An earlier README claimed 0.15 vehicles MAE per 15-minute bin. No raw run or manifest supports it, and it was
  removed (`docs/hamburg-readme-case.md`).
- The September record reports station 30666 improving from 40.0 to 3.125 vehicles per formal 15-minute bin and
  from 37.4 to 2.9 across ten bins, for one station and four E1 loops, with diagnostic signal timing and results
  stored outside the repository
  (`docs/development-history/ring1-road-continuity-and-calibration-2026-09-11.md`). The case page says those
  numbers "have not been reproduced from the current repository's input package".
- The July "V1" case was later replayed to zero error on all 40 station bins with 5,037 vehicles, but that
  counts unique station entry notifications; its native `nVehContrib` comparison has MAE 12.825
  (`benchmarks/hamburg_ring1_readme_v1_zero_20261023_v1/README.md` as summarized in
  `docs/development-history/hamburg-readme-case-log-2026-10-24.md`).

Best measured result. Chronological OD feedback: MAE 2.115384615, TAE 275, SSE 2833, maximum error 22 over the
130 main-window values; all 8,589 vehicles enter and arrive with zero waiting, running, collisions, teleports or
discards; the 56 values for 535 Z5 to Z8 are exact. Initialization TAE is 97; over all 182 values TAE is 372 and
derived station MAE is 6.125. The result cannot be attributed to the last change alone
(`docs/hamburg-readme-case.md`, `docs/development-history/hamburg-readme-case-log-2026-10-24.md`).

Progression of the main-window field MAE (all from
`docs/development-history/hamburg-readme-case-log-2026-10-24.md`; "invalid" means the run had collisions,
teleports or vehicles that never entered or finished):

| Step | Field MAE | Run validity |
|---|---:|---|
| End-to-end workflow trial (10-21) | not accepted | invalid: 50 collisions, 50 teleports, 2,242 never inserted |
| Local lane guidance | 20.154 | invalid: 1,587 never inserted |
| Global junction-body hold | 25.077 | invalid: 2,771 never entered; candidate rejected |
| Localized hold, complete run | 13.885 | invalid: 1 collision, 1 teleport |
| Primary-entry measurement (10-22) | 12.962 | invalid: 644 uninserted, 306 running |
| Pruned 236-road corridor | 12.753846 | invalid: 1 collision, 621 uninserted; not accepted as an improvement |
| SPSA first round (V3), initial to final | 14.923077 to 15.646154 | invalid: six collisions in the final run |
| Alsterglacis branch repair | 14.030769 to 9.838462 | 178 waiting, 227 running |
| LSA119 single-connection fix | 5.961538 | 68 waiting, 50 running |
| OD response probe `probe-minus1` | 5.092308 | 7 waiting, 14 running |
| 197 through-connection correction | 4.653846 | 34 running |
| GS266 priority hypothesis at the 119 merge | 3.715385 | healthy: all 8,640 arrive |
| 209 lane-connection comparison | 3.238462 | healthy |
| 525 partial-control comparison | 3.038462 | healthy |
| 535 late-departure comparison | 2.807692 | healthy |
| Late-demand quantity comparison (8,597 vehicles) | 2.492308 | healthy |
| Chronological OD feedback (8,589 vehicles) | 2.115384615 | healthy |

Several steps in this chain are declared model hypotheses, not verified field facts: the priority direction at
the merge after 119, the removed signal bindings at 525, and the 209 lane order are each marked as hypothesis or
`review_required` in the log.

Negative or inconclusive results that the sources record explicitly:

- SPSA on the 21-OD, 14-interval (294-cell) demand: the first round ended worse than it started; the five-round
  extension stopped after two evaluations because of a collision and teleport; the final five-round joint OD
  study ended at MAE 6.2 and "none improves the initial count fit". The method note says five updates do not
  establish convergence (`docs/development-history/hamburg-readme-case-log-2026-10-24.md`,
  `docs/research/hamburg-spsa-od-method-2026-10-22-v1.md`).
- Departure-time translation does not work as a demand response. Batches of 16, 32, 64 and 107 retimed vehicles
  all worsened the native error; a one-vehicle 31-second delay left that vehicle's detector time unchanged while
  253 other vehicles changed their period; the bounded joint OD proposal predicted an absolute error of
  368.413577 and measured 504. The method note names the cause: one run's departure-to-passage relation was used
  to predict counts after changing demand (`docs/research/hamburg-classic-calibration-2026-10-23.md`, run log).
- Fixing the recorded signal colours of a reference run reproduces that run exactly but does not make departure
  adjustments improve the fit (fixed-history packages, run log).
- Corridor pruning from 360 to 236 normal roads did not improve calibration; the combined uninserted and running
  total rose from 950 to 1,015. The 18-source literature note says the literature gives no rule that fewer side
  roads improve count accuracy (`docs/research/hamburg-pruning-literature-2026-10-22-v1.md`, run log).
- Spillback: receiving queues reached lane starts while upstream queues faced green at 119; the source says this
  supports model spillback and does not establish excess demand or real signal timing. Both spillback control
  trials remained invalid. Fixing all 58 remaining OSM signal programs to nominal sequences worsened the
  initialization MAE from 4.635 to 10.885 (run log).
- Signal capacity: one approach (LSA200 K8) gets 5 s green per 90 s in the installed source program; the source
  says this identifies a constrained approach under the declared model and does not justify changing the program
  (run log).
- Rejected alternatives with full results kept: western-entry share, shared-population (two-field) demand,
  native-lag departure windows, multifield substitutions, lane-level foe removal at the 119 merge (MAE 5.938462),
  normal-road exit prior (MAE 4.261538), causal initialization-prefix candidates, the Z5 departure spread and
  the 761 fan-out (run log).
- A quantity limit was identified: with fixed field assignments and initialization counts, at most 521 requests
  can contribute to Z5 in the main window against a target of 522, so that restricted realization cannot reach
  zero residuals. The source says this does not explain the remaining large errors (run log).
- Collisions were traced to specific mechanisms (lane changes while a vehicle's rear still occupies the turning
  connection; a 2.10 m connector blocked by the global hold) and to two short clearance gaps in a generated
  LSA119 program (3 s against a required 7 s and 3 s against 4 s) (`docs/hamburg-readme-case.md`,
  `docs/research/ring1-data-led-driver-scope-2026-10-21.md`).

Construction and data checks:

- 92 of the 114 official motor movements are verified by driving probes on the 467-road scope (104: 13/14,
  118: 17/26, 119: 16/16, 200: 27/39, 535: 19/19); 22 remain unresolved. The September record gives a different
  figure, 99 of 114 built with 15 open, for the earlier construction
  (`docs/hamburg-readme-case.md`, September record). The two figures refer to different network versions.
- The frozen count window has 390 five-minute field observations and 40 station totals; an independent
  aggregation reproduces all 40. All 13 detector points lie within 0.80 m along and 2.16 m lateral of their
  reference, which the source says does not establish surveyed sensor positions (`docs/hamburg-readme-case.md`).
- Signal observations: one primary stream at each of 104, 118 and 200 returned an event in the window; streams
  at 119 and 535 returned none, and their published metadata ends in 2024. The frozen OCIT files are static
  programs whose use during the count window is not established (`docs/hamburg-readme-case.md`).
- OCIT intergreens: seven selected source programs contain 850 matrix entries and their expanded timelines
  satisfy all 850 (`docs/hamburg-readme-case.md`).
- Offline demand pool M1.2: 6,297 vehicles satisfy all 130 field equations with no turnaround or repeated
  junction, with a matching lower bound of 6,297; these are offline proposals, not native results
  (`docs/hamburg-readme-case.md`).
- Libsumo reproduces the native run exactly at 1.75 times the speed (958.258 s to 547.051 s) (run log).
- Windows and Linux replays of the construction give identical canonical network and detector XML
  (`docs/hamburg-readme-case.md`).

Experiment packages by date (counted from the directory names in `benchmarks/`):

| Date in package name | Packages | Main themes |
|---|---:|---|
| 20261020 | 4 | official sources, count window, road scope, LSA200 aerial reference |
| 20261021 | 28 | count probe, demand pools M1/M1.1/M1.2, M2 control, lane and junction-body holds, collision traces, entry and exit priors, initialization, Z15 routes, capacity screen, end-to-end trial |
| 20261022 | 22 | primary and western entry, shared population, spillback diagnosis and repair, control diagnosis and sources, pruned corridor and pruning literature, OD definition, first SPSA rounds |
| 20261023 | 23 | SPSA completion and five rounds, split fan-out and straight-order collision fixes, libsumo parity, branch repair, classical OD probes, multifield tests, 197 and 119 corrections, README V1 replay |
| 20261024 | 21 | fixed simulated histories, offsets, 209/525/535/761 comparisons, joint OD feedback, prefix studies, quantity feedback, chronological OD feedback, review handoff |

Every package has its own `README.md` with inputs, commands and results (checked: none of the 98 lacks one).

### Where it is in the tag

- Docs: `docs/hamburg-readme-case.md`, `docs/development-history/hamburg-readme-case-log-2026-10-24.md`,
  `docs/development-history/ring1-road-continuity-and-calibration-2026-09-11.md`, and in `docs/research/`:
  `hamburg-classic-calibration-2026-10-23.md`, `hamburg-spsa-od-method-2026-10-22-v1.md`,
  `hamburg-pruning-literature-2026-10-22-v1.md`, `ring1-count-fit-basis-2026-10-20.md` and
  `ring1-count-fit-basis-2026-10-21-v2.md`, `ocit-program-timelines-2026-10-21.md`, and the ten dated
  `ring1-*-2026-10-21*.md` notes (driver scope, junction-body hold, collision trace, through-route coverage,
  primary exit prior, Z15 K2 routes, Z15 K8 route delay, entry prefix test, initialization demand v1 and v2).
- Benchmarks: `benchmarks/hamburg_ring1_*` (98 packages). Entry points: the best run
  `hamburg_ring1_chronological_od_feedback_20261024_v1/` (with `reproduce.py`), the control comparison
  `hamburg_ring1_275_fixed_history_20261024_v1/`, the external review handoff
  `hamburg_ring1_review_handoff_20261024_v1/`, the inputs `hamburg_ring1_official_sources_20261020_v1/`,
  `hamburg_ring1_count_window_20261020_v1/` and `hamburg_ring1_road_scope_20261020_v1/`.
- Code: in `plugins/astra-sumo/src/astra_sumo/core/hamburg/`: `hamburg_corridor_calibration.py`,
  `hamburg_corridor_pruning.py`, `hamburg_readme_*.py`, `hamburg_od_*.py`, `hamburg_spillback*.py`,
  `hamburg_capacity_screen.py`, `hamburg_collision_trace.py`, `hamburg_junction_body_hold.py`,
  `hamburg_departure_probe.py`, `hamburg_event_retiming.py`, `hamburg_entry_prior.py`, `hamburg_exit_prior.py`,
  `hamburg_initialization.py`, `hamburg_shared_population.py`, `hamburg_through_routes.py`,
  `hamburg_z15_routes.py`, `hamburg_route_delay.py`, `hamburg_197_through_support.py`,
  `hamburg_primary_branch_repair.py`, `hamburg_control_*.py`; elsewhere in `core/`: `spsa.py`,
  `od_time_redistribution.py`, `native_temporal_feedback.py`, `lane_section_hold.py`, `demand_route_pool.py`,
  `demand_route_attribution.py`, `detector_demand_replay.py`, `ocit_c_programs.py`,
  `core/junction/junction_split_fanout.py`, `core/junction/junction_straight_geometry.py`.
- Scripts: `run_hamburg_readme_pipeline.py`, `run_hamburg_od_spsa.py`, `audit_hamburg_od_definition.py`,
  `build_hamburg_readme_control.py`, `build_hamburg_readme_demand.py`, `fetch_hamburg_readme_initialization.py`,
  `prepare_hamburg_readme_initialization.py`, `probe_hamburg_*.py`, `screen_hamburg_signal_capacity.py`,
  `screen_hamburg_signal_windows.py`, `trace_hamburg_collisions.py`, `diagnose_hamburg_z15_flow.py`,
  `analyze_hamburg_temporal_feedback.py`, `attribute_hamburg_indirect_routes.py`, `hamburg_event_retiming.py`,
  `inspect_hamburg_control.py`, `inventory_hamburg_motor_dark_links.py`, `materialize_hamburg_a_prime.py`,
  `rebuild_hamburg_calibration_baseline.py`, `summarize_hamburg_readme.py`.
- Example: `examples/06_hamburg_ring1_demo/`. Tests: `tests/test_hamburg_*.py`.

---

## 9. Twin profiler (M1 to M4) and the Ring 1 fragility check

### What was tried

The twin profiler applied a "kernel tuning" discipline to the Ring 1 model: one frozen, hash-pinned goal, a
pass/fail test, one benchmark number and a profiler that shows where the residual error sits. The design has
five milestones. M1 is an offline Calibrate profiler that runs no SUMO. M2 tries to calibrate a statistical gate
for accepting a calibration candidate, using known-answer demand-timing perturbations and ensembles of judged
runs. M3 is a Build profiler with hard invariants (G0), a violation vector V and two dynamic guards (L2 all-turn
smoke, L3 frozen-trip routeability). M4 was to run loops without an agent, and M5 an agent loop. After M2 failed
its exit criterion, a pre-registered "fragility check" localized the Ring 1 parent's own failures and tested M3
Build fixes for them.

### What came out

All results are explore evidence under the supplied SUMO model, with no field claim, no safety claim and no
promotion authority (`docs/research/ring1-fragility-results-2026-10-26.md`).

- M1: reproduces the tracked parent score (TAE 275 over the 130 main rows, 83/130 exact) and the supply bound
  B1 = 51: the 8,589 requests are 51 short of the 8,640 initialization-plus-main targets, so any change that
  keeps request totals leaves at least 51 vehicles of error over the 182 rows. The design's first-version claims
  "quantity floor 51" and "224 headroom" were withdrawn
  (`docs/research/twin-profiler-design-v2-2026-10-25.md`, fragility results).
- M2: 106 judge runs, stopped at stage C3. C1 kept the rolling-hour objective ms4 (excess 105.5, jackknife z 2.43
  on 8 fresh parent draws) but found a parent collision. C2 qualified one positive (`cell_depart_shift:107:900`).
  C3, 48 runs on secret keys committed before the runs, failed its frozen gate: the positive was `unhealthy` at
  H2, and its primary test gave T = -7.745, p = 0.352 at an approximate power of 0.47. C4 was not run. C3 also
  showed the parent itself colliding and gridlocking (fragility results;
  `docs/research/twin-profiler-m2-c3-result-2026-10-26.md`). A review of the M2 protocol v3 gave "good = false"
  for C2/C3 and was answered by amendment A1 before any C1 result was read (fragility results, section 5).
- M3: known-answer harnesses K1 (46 cases) and K2 (8 cases) pass all their checks (fragility results).
- Fragility census over the 106 M2 runs: 7 unhealthy runs (5 collision runs at site S02, 2 gridlock runs at site
  S01) and 1,046 emergency brakings, at least one in every run. The parent network carries 25 network-wide
  Connection Mode structural failures, so every Build goal on it is `source_dirty` and needs a human for
  promotion (fragility results, section 2).
- Candidates: F1 (delete a never-green link at LSA535) failed G0 because netconvert reshaped retained paths at
  the edited junction (five paths moved by more than 0.5 m). F2 (add one lane connection at the S01 weave)
  passed G0 and L2 but failed L3 on 2 of 10 seeds with a collision about 0.6 km away, so it screened
  `dynamic_hard`. F3 did not form. S02 needs a compound edit the tool cannot express (fragility results,
  section 3).
- F2 diagnostic run, 16 draws: the S01 wrong-lane standstill occurred in 0 of 16 draws against 22 of 46 parent
  draws; exact one-sided test p = 14430/62755763 = 0.00023. No gridlock, collision or teleport in the 16 draws.
  The reviewer's point, accepted in the report, is that this p value is "exploratory diagnostic evidence, not a
  selection-adjusted confirmation", because the same historical draws selected the site and the fix. The
  decision label is `diagnostic_only` (fragility results, sections 4 and 5).
- The report lists what cannot be claimed: an accepted fix, field correctness, traffic safety, a gridlock or
  collision rate, a calibration improvement, or generalization beyond the one count day (2026-10-19).
- Three errors in the first version of the results report were corrected after review (S04 braking timing,
  provenance of the basis documents, commit of a selector fix); no number of the F2 result changed.
- M4: only a plan exists. It proposes a replacement for the design's M4 and leaves the decision to the owner
  (owner decision OD0), because the design gates its Calibrate loops on an M2 exit criterion that M2 did not
  meet. The plan "runs nothing" and estimates about 10.5 days of code and 330 to 346 Calibrate runs with the
  recommended checks (`docs/research/twin-profiler-m4-plan-2026-10-26.md`). No M4 result note is in the tag;
  whether any part of M4 ran is not stated. M5 is deferred in the design.
- The run stores (`E:\twin-store\...`) and the session archive with review records are on the author's machine
  and are not in the tag (stated in the fragility results, section 1).

### Where it is in the tag

- Docs (`docs/research/`): `twin-profiler-design-v2-2026-10-25.md`, `twin-profiler-m2-protocol-v3-2026-10-26.md`,
  `twin-profiler-m2-decisions-2026-10-26.md`, `twin-profiler-m2-c1-result-2026-10-26.md`,
  `twin-profiler-m2-c2-result-2026-10-26.md`, `twin-profiler-m2-c3-result-2026-10-26.md`,
  `ring1-fragility-prereg-2026-10-26.md`, `ring1-fragility-owner-decisions-2026-10-26.md`,
  `ring1-fragility-results-2026-10-26.md`, `twin-profiler-m4-plan-2026-10-26.md`.
- Code: `plugins/astra-sumo/src/astra_sumo/twin/` (31 modules: `goal.py`, `count_profile.py`, `invariants.py`,
  `runner.py`, `ensemble.py`, `ensemble_profile.py`, `gate_rules.py`, `guards.py`, `m2_stage.py`,
  `m2_qualify.py`, `k3.py`, `perturb.py`, `scenario_ops.py`, `build_profile.py`, `build_gate.py`,
  `known_answers.py`, `movement_guard.py`, `fragility.py`, `control_reindex.py`, `declared_targets.py`,
  `doctor.py`, `render.py` and others).
- Script: `plugins/astra-sumo/scripts/astra_twin.py`. Fixtures: `tests/fixtures/twin_m2/`.
- The Calibrate parent the profiler works on is the best Ring 1 run of section 8.

---

## 10. Network construction and scoped-edit preservation experiments

### What was tried

A group of October experiments checked what a scoped network edit really changes when netconvert rebuilds a
network, and built frozen regression fixtures from the findings. They are the measured background of the typed
edit commands (`astra network verify-edit`, `astra network calibrate`), which are product features. The topics
were stop-line movement, lane logical lengths, coordinate precision during construction, preservation of loaded
link relations across construction stages, lane binding from official MAP geometry, and netconvert
nondeterminism on roundabouts.

### What came out

- Roundabout grouping: a five-node synthetic OSM input with two touching roundabout ways gave 4 different
  roundabout groupings in 64 processes of native netconvert 1.27.1 with identical arguments and seed. It was
  reported upstream as SUMO issue #18375 on 2026-10-15 (`benchmarks/netconvert_roundabout_repro_v1/README.md`).
- Stop-line movement: the old implementation reimported the whole network and removed four internal waiting
  junctions at LSA2349, so trajectories diverged away from the edited road. A direct geometric transfer with zero
  netconvert rebuilds changed the longitudinal stop-line error from +4.734841 m to +0.004841 m (lateral error
  stays -2.816698 m) with no changed fact outside the scope. The first version used per-lane logical lengths; an
  independent review found that inconsistent with netconvert, and v2 (`stop_line_edge_mean_3d`) supersedes it
  (`benchmarks/network_stop_line_preservation_20261016_v1/README.md`, `..._v2/README.md`).
- Coordinate precision: SUMO 1.27.1 rounds inputs before computing geometry, so `--precision` affects
  construction. At precision 2 one target length was 195.76 m in a global import against 200.25 m normalized and
  a connection existed only in one of them; at precision 6 both gave 200.246618 m
  (`benchmarks/coordinate_precision_20261018_v1/README.md`).
- Hamburg construction trace: three interacting causes of a bad rebuild were identified (nearest-lane matching
  assigned two official lanes to one source lane; a separate logical length per ordinary lane; an incomplete road
  mouth). One intermediate candidate extended a lane 46.01 m past the official stop and was kept as a failed
  record. After repair, ordinary roads with unequal logical lane lengths fell from 18 to zero and all 16 official
  vehicle movements were materialized (`benchmarks/network_construction_20261016_v1/README.md`).
- Loaded link preservation: three edited junctions and 125 retained junctions compared with no differences; the
  workflow still reports `review_required`, and the fixture "supports no traffic-improvement or field-validity
  claim" (`benchmarks/hamburg_loaded_links_20261018_v1/README.md`).
- Fixed-cohort driving diagnosis: 100 synthetic requests under three seeds gave 64, 100 and 60 arrivals, with
  one recorded collision in two of the seeds; "none of these runs supports a clean performance improvement
  claim". Two networks with equal element multisets but different element order produced different
  trajectories, so static equality does not establish runtime equivalence
  (`benchmarks/hamburg_cohort_diagnosis_20261016_v1/README.md`).
- Calibration follow-up: both sites produce motor-lane measurements (10 lanes at 2349, 11 at 2394) as automatic
  associations with unresolved field correspondence; the record "does not accept a network for publication"
  (`benchmarks/network_calibration_followup_20261016_v1/README.md`).
- Approach references: four of six approaches already have the required structure; two remain review cases
  (`benchmarks/hamburg_approach_reference_20261016_v1/README.md`).

### Where it is in the tag

- Benchmarks: `network_stop_line_preservation_20261016_v1/` and `_v2/`, `coordinate_precision_20261018_v1/`,
  `network_construction_20261016_v1/`, `network_calibration_followup_20261016_v1/`,
  `hamburg_loaded_links_20261018_v1/`, `hamburg_cohort_diagnosis_20261016_v1/`,
  `hamburg_approach_reference_20261016_v1/`, `netconvert_roundabout_repro_v1/`.
- Docs: `docs/network-edit-operations.md`, `docs/network-calibration.md`, `docs/edit-specific-applicability.md`,
  `docs/traffic-effect-review.md`, `docs/load-replay.md`.
- Code: `plugins/astra-sumo/src/astra_sumo/core/network_edit_operations.py`, `core/network_calibration.py`,
  `core/local_network_conversion.py`, `core/network/` (geometry freeze, rebuild probe, link semantics, length
  audit, edit applicability), `core/paired_driving.py`, `core/traffic_effect_review.py`, `core/load_replay.py`.
- Scripts: `audit_network_lengths.py`, `compare_driving_cohort.py`, `evaluate_hamburg_network_calibration.py`,
  `generate_hamburg_approach_retention.py`, `probe_permission_geometry_preservation.py`,
  `probe_scoped_lane_width.py`.
- Tests: `tests/test_coordinate_precision_reference.py`, `tests/test_hamburg_loaded_link_reference.py`,
  `tests/test_hamburg_existing_approach_reference.py`, `tests/test_hamburg_cohort_diagnosis_fixture.py`.

---

## 11. NetEdit session automation and background review

### What was tried

Two ways of using NetEdit from an agent were built. A background reviewer loads a network, switches modes and
captures the NetEdit window without global keyboard or mouse input, bound to the network hash. A session tool
(`open`, `observe`, `act`, `finalize`, `abort`) performs single real edits such as a junction join in a NetEdit
process it launched itself, with a screenshot hash before every input and machine audits on the saved candidate.

### What came out

All from `docs/hamburg-digital-twin-development-log.md` (rows 2026-07-20 to 2026-07-22):

- Background Win32 `SendMessage` reported success but did not execute the join or change the file; real
  target-window input did. The log's conclusion is that a transport acknowledgement is not edit evidence.
- The real four-node join at Hamburg node 5 produced an oversized central junction polygon. The hardened session
  run passed the selection-lock, identity, SUMO-load and audit-integrity gates but failed surface comparison and
  Connection Mode, so its result was `fail`. The outside-scope gate passed (244 junctions, 320 edges, 1,438
  connections and 62 TLS programs unchanged), which showed that scope preservation and local geometric
  correctness are independent.
- Even when every machine gate passes, a GUI candidate stays `review_required`.
- Safety behaviour: the tool refuses to inject input while any physical key or button is down, and the capture
  guard blocked runs when the keyboard layout was Chinese until the check was moved to the private NetEdit
  window.
- The background reviewer was made the mandatory default for screenshots, and the older foreground capture
  command fails closed. The reviewer cannot prove that the attribute pane entered junction inspection without
  foreground input; the session tool is the stated fallback for that one case.
- A drawn polygon was rejected as Inspect evidence because a polygon is not a SUMO junction.

### Where it is in the tag

- Code: `plugins/astra-sumo/src/astra_sumo/core/netedit.py`, `tools/netedit_tools.py`, the `netedit` profile in
  `server.py`.
- Scripts: `netedit_background_review.py`, `netedit_connection_capture.py`.
- Docs: `docs/mcp-tool-catalog.md` (the four-tool `netedit` profile), `docs/network-aerial-review.md`,
  `docs/hamburg-sandtorkai-case-notes.md` (section "NetEdit review").

---

## 12. Public reference corpus

### What was tried

Published SUMO scenario networks were frozen as development references so that a cleanup method can be compared
against a published model without waiting for a human study. The corpus pins exact Git revisions of four models
from three cities (TUM Ingolstadt, LuST, MoST, InTAS), verifies every file by size and SHA-256, extracts model
targets (junction records, joined-member traces, connections), and compares a candidate by exact registration
with no nearest-junction guess. A second catalog adds the historical MoST prepared input and reruns the
published import recipe as a control.

### What came out

- All records are `development_only`. The page states that the comparison checks do not establish field
  defects, calibrated demand, collision risk or automatic-cleaning precision
  (`docs/public-reference-corpus.md`).
- Only the InTAS revision pair gives traceable model-relative labels: two added and four removed ordinary
  connections around a documented correction. With SUMO 1.27.1 the preceding InTAS network fails to load because
  one internal lane has two predecessors; it is kept for static checks and reported as `review_required`
  (`docs/public-reference-corpus.md`).
- For TUM Ingolstadt the original OSM input is absent; for LuST and the newer MoST input the relationship to the
  published network is unverified (`docs/public-reference-corpus.md`,
  `benchmarks/public_network_development_v1/README.md`).
- The MoST supplement and its dated controls (recipe control, coordinate-frame repeat, source sensitivity,
  contour identity and others) are recorded per file in `benchmarks/public_network_development_v2/`. Their
  individual results were not reviewed for this document (section 15).
- The repository stores the catalog and code only; it does not redistribute the downloaded upstream networks
  (`docs/public-reference-corpus.md`).

### Where it is in the tag

- Docs: `docs/public-reference-corpus.md`.
- Benchmarks: `benchmarks/public_network_development_v1/` (`catalog.json`),
  `benchmarks/public_network_development_v2/` (catalog, README and about 40 dated control notes with JSON records).
- Code: `plugins/astra-sumo/src/astra_sumo/core/public_reference_corpus.py`, `core/benchmark_references.py`,
  `core/reference_net_facts.py`, `core/prepared_source_facts.py`, `core/prepared_source_registration.py`.
- CLI in the tag: `astra network reference-corpus`, `astra network reference-check`.

---

## 13. Surveys and design proposals (2026-11)

### What was tried

Three notes dated 2026-11-16 look outward. One surveys public projects that combine LLM agents or reinforcement
learning with SUMO and records what may be reused under each licence. One reviews public benchmarks and
evaluation tools close to ASTRA. One proposes a controller interface so that a user can run an own
signal-control method on ASTRA-built scenarios against fixed baselines.

### What came out

- These are snapshots and a proposal. Each says it does not change the product boundary; the controller
  interface note says "Nothing in this document is implemented"
  (`docs/research/control-interface-design-2026-11.md`).
- Reuse rule recorded by the survey: learn the idea and write ASTRA's own code; copy code only after an explicit
  decision and only where the licence allows it; GPL-3.0 and unlicensed projects are idea-only
  (`docs/research/ai-sumo-project-survey-2026-11.md`).
- The survey's position statement is that none of the surveyed projects builds networks from real data with
  deterministic checks and a provenance record per stage (same file). This is the survey author's reading of the
  listed projects on that date, not a measured comparison.
- The landscape note lists what ASTRA lacked on that date: a controller interface for user methods, runnable
  baseline controllers, a frozen scenario set for controller comparison, and a fixed metric set with repeated
  seeds. It also notes that the Hamburg Ring 1 packages are calibration and diagnosis packages, not a scenario
  set for controller comparison (`docs/research/benchmark-landscape-2026-11.md`).

### Where it is in the tag

- `docs/research/ai-sumo-project-survey-2026-11.md`, `docs/research/benchmark-landscape-2026-11.md`,
  `docs/research/control-interface-design-2026-11.md`.
- Related existing material: `examples/01_signal_control_audit/`.

---

## 14. What the product keeps from this work

The tag does not contain a list of what survives the reduction of the main branch, so the statements below are
limited to rules and findings that the tag's own documents say were adopted into the product code or rules at
the time of the tag. Whether each of them remains after the reduction is not stated in the sources.

Contributor rules that match findings of the research lines (`AGENTS.md`, section "Domain rules", which says "Code and
tests enforce these"):

- An input file is never modified or overwritten; candidates and reports go to a new path. This is the
  source/candidate identity rule of the corridor study (section 1).
- A network edit reports every change outside its declared scope (sections 1 and 10).
- Review overlays contain only display elements (`additional`, `poi`, `poly`, `param`) (section 1).
- "SUMO load, route completion or a better KPI does not prove topology, demand, control or field correctness.
  Detector counts are not OD. A missing detector interval is unknown, not zero." Sections 7, 8 and 9 report
  results consistent with this rule; `AGENTS.md` does not say which experiment prompted it.
- A generated `.net.xml` is not edited by hand; NetEdit is opened with `astra-netedit` and screenshots are taken
  with `netedit_background_review.py`, never by driving the user's desktop (section 11).
- No text from RiLSA, DIN/EN or OCIT documents and no proprietary detector feeds are committed; the DL-DE-BY-2.0
  attribution stays on Hamburg open data.

Adoptions stated in documents:

- The code-native Connection Mode audit is "a default OSM-workflow gate" and the standard NEMA stage runs in
  scan-only mode inside the OSM workflow (`docs/architecture.md`).
- Three decision tiers (automatic-safe, review-required, blocked) and a public gate that accepts persisted
  evidence but no caller-supplied numeric allowances (`docs/architecture.md`,
  `docs/architecture-audit-2026-07-13.md`).
- Traffic side is an explicit build input; left-hand inputs use `netconvert --lefthand`. This fix came from the
  first Sydney corridor (`docs/torii-corridor-human-modeling-implementation-status.md`).
- "A shared TLS controller does not imply one physical junction" is stated as the rule for target-city edits
  (`docs/ingolstadt-human-cleaning-teacher-protocol.md`) and as the reason controller membership alone is not
  accepted as proof for a join (`docs/architecture.md`).
- The scoped converter and typed geometry commands supply coordinate precision 6 when the caller gives none
  (`benchmarks/coordinate_precision_20261018_v1/README.md`, section "Application change").
- "Current construction uses the revised `stop_line_edge_mean_3d` method" for stop-line moves
  (`benchmarks/network_stop_line_preservation_20261016_v1/README.md`).
- The background NetEdit reviewer is the mandatory default for screenshots
  (`docs/hamburg-digital-twin-development-log.md`).
- The SPSA runner has a `--stop-on-unsafe` switch and reads declared junction-body hold nodes from the prepared
  scenario (`docs/development-history/hamburg-readme-case-log-2026-10-24.md`).
- The README no longer publishes a Hamburg error value: the 0.15 MAE claim was removed and the case is described
  as being revalidated (`README.md`, `docs/hamburg-readme-case.md`).
- The road-arm and intersection pages say the classifiers back the product commands `astra intersection classify`
  and `astra signal classify` (section 5).
- The reuse rule for outside projects (section 13) is stated as the default rule for all surveyed projects.

Not stated in the sources: whether the twin profiler, the corridor audit benchmarks, the teacher-guided repair
queue, the teacher-free workflows or the public reference corpus are kept, changed or removed by the reduction.

---

## 15. Not verified or left out

Material the documents refer to that is not in the tag:

- `benchmarks/corridor_human_modeling_v1/` (benchmark matrices such as `synthetic_fault_matrix.v1.json`, the
  pre-registration, the certification envelope and the frozen evidence JSON files of section 1). The path does
  not exist in the tag, and a search of the tag found no file with those names. The numbers in section 1
  therefore rest on the status documents only.
- Run outputs under `outputs/` and `artifacts/` (gitignored by project rule), including the Ingolstadt
  curriculum, the teacher-free verification reports and the Sandtorkai workflow manifests.
- `external_micro_junction_audit.py` and `scripts/census_hamburg_signal_coverage.py`, both named in the Hamburg
  logs; no file with either name is outside the packaged code copies in the benchmarks.
- The twin profiler run stores and review records (`E:\twin-store`, session archive), which the results report
  says are local to the author's machine.

Not reviewed in detail:

- The 98 `benchmarks/hamburg_ring1_*` package READMEs individually. Section 8 uses the case page and the run
  log, which summarize each package; only the presence of a README in every package was checked.
- The dated notes inside `benchmarks/public_network_development_v2/` and the follow-up notes inside
  `benchmarks/network_construction_20261016_v1/` beyond its README.
- `docs/research/twin-profiler-design-v2-2026-10-25.md` (about 150 KB) and
  `docs/research/twin-profiler-m4-plan-2026-10-26.md` (about 90 KB) beyond their summaries; the M2 protocol v3,
  M2 decisions, C1 and C2 result notes and the fragility pre-registration and owner decisions were not read
  directly. Their content is taken from the summary in the fragility results.
- `docs/research/hamburg-pruning-literature-2026-10-22-v1.md` beyond its conclusion, the first count-fit basis
  note, and the ten short `ring1-*-2026-10-21` notes other than the driver-scope note.
- `docs/torii-corridor-human-modeling-research-plan.md` (about 53 KB): only its outline was read. Hypotheses and
  thresholds in it are not reproduced here.
- `docs/held-out-corridor-blind-review-protocol.md` (v1): described from the status documents.
- The MATSim import (`road_network/matsim_network.py`, `road_network/matsim_sumo.py`, `tools/matsim_tools.py`),
  parking facilities (`docs/parking-facilities.md`, `core/parking_facilities.py`), motion review and load replay.
  They look like product features rather than research lines and were not examined. For parking, the page states
  that facility recognition and the aerial overview are implemented and that a simplified SUMO-GUI view and
  parking simulation are not.
- The legacy MCP tool profile (`plugins/astra-sumo/src/astra_sumo/legacy_tools.py`, listed in
  `docs/mcp-tool-catalog.md`): not inventoried tool by tool.
- The 87 scripts in `plugins/astra-sumo/scripts/` were assigned to lines by name and by the documents that cite
  them, not by reading each script.
- Source code was read at the level of module docstrings and file names. Several packages have no module
  docstrings (`corridor/`, most of `intersection/`), so their description relies on the documents.

Cautions about the numbers:

- Test counts in the sources (for example "1,329 tests passed", "1132 passed") describe the repository on the
  day of each note and were not rechecked.
- Where two documents give different figures for what looks like the same quantity (99 of 114 against 92 of 114
  official movements; 77 against 29 positive joins; W4 replay v12 against v19b), both are given in the section
  concerned with the reason the sources state.
