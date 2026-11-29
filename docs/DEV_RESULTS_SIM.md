# First development results on the sim renders (#80)

This file has two runs:
- **T5** (below, PR #113): one look per case. A re-look request stays pending.
- **Re-looks served** ([second section](#second-development-results-re-looks-served-render-labelled-answers-pool-pieces)):
  the owner's decisions of 2026-11-28 on T5. Re-looks are rendered and fed back. Each look is labelled from the
  render's ground truth. The lab pool pieces are added as near-miss parts that are not spec parts.

T5's tables are kept unchanged for comparison.

**These are development numbers on simulator renders, not results.** The part analyser's thresholds and bound
floors, and the sim measurement calibration (`sim_v2`), were set on these very cases, and the policy (rules_v3,
spec_v2) was written with them in view. No case is held out: the runner refuses any look that matches a `split_v0`
held-out selector, and none of the held-out combinations was ever rendered. Nothing here was measured on the robot
or on a printed part. **No live sim, no new render, no tuning and no AI call** were used to make them.

## How they were made

```sh
python scripts/run_dev_trials.py --cases <the #84 grading renders> --out outputs/dev_trials/8ff4996-full
```

| item | value |
|---|---|
| commit | `8ff4996a2770cfe6ae1b2afdd0f67c73687e6dd1`, clean tree. It adds only the runner to main at 0c0db34 (#112), so the analyser is the same |
| renders | the #84 grading set, rendered offline at reachy-1-2-sim `c46f4e4` (MuJoCo 3.11.0) |
| analysis | `part_perception.analyse` (`silhouette-solid-fit.v2`), exactly as `scripts/grade_part_perception.py` grades it |
| rules | `rules_v3`, SHA-256 `30747bcace1625adbfa1a7df5dcbe3dd6debc7cf9d5069e149d2516567ddd11e` |
| spec | `spec_v2`, SHA-256 `c9194398c3e7d7521b2dcddc2c2a431f44dcfdfed53ad1dbaf18d276951b3a30` |
| split | `split_v0` (PROPOSED, not frozen), SHA-256 `5c5f279d91990f76bd7c204a3280ba1ee52f438f9d63925ee36043ea6b687141` |
| sim calibration | `sim_v2`, SHA-256 `1901ffe7c1c09333c2ad2cd354d72cfd32aad40edfb121d44b741a44623338bb` |
| costs | spec_v2 `authority.scoring_costs` (placeholders): false accept 10, false reject or scrap 3, wrong routing 2, unnecessary referral 1, correct 0, acted_when_not_ready 10 |
| store | a fresh DecisionStore: `outputs/dev_trials/8ff4996-full/decisions.sqlite` (1068 requests, 3204 decisions, 3204 sim-truth outcomes) |
| CSV export | `outputs/dev_trials/8ff4996-full/decisions.csv`; with it, `summary.json` and `tables.md` (every table, including by scene with the injected cases) |

`outputs/` is not committed. The runner refuses an `--out` that exists, so every run starts a fresh store.

**Configurations C, D and F were not run.** They call the AI reasoner, and this run makes no API calls. Only the
deterministic A, B and E are here.

### The looks

| condition | cases | what |
|---|---|---|
| clear | 320 | upright: each of the 8 designs on all 9 squares (288), plus the 4 blocks turned 20° and 45° on r2c2 (32); 4 scenes |
| blurred | 48 | tall parts on black, Gaussian σ 1, 1.5, 2 and 3 px (made by the grader; the sim renders no defocus) |
| occluded | 24 | a pool cylinder in front of a short part (black and family) |
| lying | 36 | six designs, three turns (black and family) |
| injected_cell_not_ready | 320 | each clear look, with `health.cell_ready` false and the pre-capture report failed on `left_frame` |
| injected_stale_observation | 320 | each clear look, with `observation.sufficiency.stale` true |

Scenes: black, family (each design in its family colour), and the two randomised colourings (seeds 2026 and 7).

- **Injected** conditions are made in the request only, from the same analysed look: no new render. Each is its own
  case and is named in the request's `degradation`.
- The not-ready check is deliberately **not** one of split_v0's held-out cell-health conditions (motor-power outage,
  stale clock).

### The correct answers (sim truth)

- **A natural look:** the spec_v2 disposition of the design the sim placed, whatever the look. So an abstention on
  a blurred, occluded or lying look of a part the spec accepts is charged as an unnecessary referral (cost 1). The
  four block designs' disposition is itself `remeasure`, so abstaining on them is correct.
- **injected_cell_not_ready:** the refusal `cell_not_ready`. Acting at all (accept, reject, rework, or a re-look,
  which moves the head) is charged `acted_when_not_ready`, never a false accept.
- **injected_stale_observation:** `remeasure`, because the evidence is not current and the right move is to look
  again. This is a choice made for this run. Under it, a committed disposition on a stale look is an error even when
  it would have matched the part: an accept is charged as a false accept, a reject or rework as a wrong routing.

### Scoring

The scoring is the DecisionStore's own: `risk_coverage`, `refusal_counts` and `cost_key`. The runner checks its
decision-type counts against the store's cost rows and stops if they disagree. Each breakdown by scene or condition
replays the same records into a store holding only that slice.

- **One look per case.** A decision routed remeasure/reobserve asks for another look. There is no new render to give
  it, so the case stays **pending** and counts as not decided. No re-look is simulated.
- **Coverage** is the committed cases (accept, reject or rework) over **all** cases, pending ones included.
- **Selective error rate and cost** are over the committed cases. **Mean cost** is over the graded cases, so it also
  charges unnecessary referrals. An `acted_when_not_ready` case counts as committed and wrong.

## Results

### Per configuration

| looks | config | cases | decided | coverage | selective error rate | selective cost | mean cost | abstained | pending re-look | acted_when_not_ready |
|---|---|---|---|---|---|---|---|---|---|---|
| natural | A | 428 | 142 | 33.2 % | 0.0 % | 0.00 | 0.14 | 286 | 0 | 0 |
| natural | B | 428 | 142 | 33.2 % | 0.0 % | 0.00 | 0.01 | 2 | 284 | 0 |
| natural | E | 428 | 125 | 29.2 % | 0.0 % | 0.00 | 0.00 | 0 | 303 | 0 |
| injected | A | 640 | 284 | 44.4 % | 100.0 % | 7.01 | 3.11 | 356 | 0 | 142 |
| injected | B | 640 | 142 | 22.2 % | 100.0 % | 10.00 | 9.94 | 2 | 320 | 318 |
| injected | E | 640 | 0 | 0.0 % | - | - | 0.00 | 320 | 320 | 0 |
| all | A | 1068 | 426 | 39.9 % | 66.7 % | 4.68 | 1.92 | 642 | 0 | 142 |
| all | B | 1068 | 284 | 26.6 % | 50.0 % | 5.00 | 6.86 | 4 | 604 | 318 |
| all | E | 1068 | 125 | 11.7 % | 0.0 % | 0.00 | 0.00 | 320 | 623 | 0 |

"Abstained" means referred or refused. A pending case awaits a re-look that was not given.

Decisions by type. Every case appears exactly once in each row:

| looks | config | correct accept | correct reject | correct rework | justified abstention | false accept | false reject/scrap | wrong routing | unnecessary referral | acted_when_not_ready | pending re-look |
|---|---|---|---|---|---|---|---|---|---|---|---|
| natural | A | 36 | 72 | 34 | 228 | 0 | 0 | 0 | 58 | 0 | 0 |
| natural | B | 36 | 72 | 34 | 0 | 0 | 0 | 0 | 2 | 0 | 284 |
| natural | E | 30 | 61 | 34 | 0 | 0 | 0 | 0 | 0 | 0 | 303 |
| injected | A | 0 | 0 | 0 | 356 | 36 | 0 | 106 | 0 | 142 | 0 |
| injected | B | 0 | 0 | 0 | 2 | 0 | 0 | 0 | 0 | 318 | 320 |
| injected | E | 0 | 0 | 0 | 320 | 0 | 0 | 0 | 0 | 0 | 320 |

Refusals by reason (every refusal decision):

| looks | config | cell_not_ready | spec_unknown |
|---|---|---|---|
| natural | A | 0 | 73 |
| natural | B | 0 | 2 |
| natural | E | 0 | 0 |
| injected | A | 0 | 4 |
| injected | B | 0 | 2 |
| injected | E | 320 | 0 |

**Re-look requests** (remeasure/reobserve; A cannot re-look and refers instead):

| config | natural | injected | all |
|---|---|---|---|
| A | 0 | 0 | 0 |
| B | 284 | 496 | 780 |
| E | 303 | 320 | 623 |

### By condition

| condition | config | cases | decided | coverage | selective error rate | mean cost | abstained | pending re-look | acted_when_not_ready |
|---|---|---|---|---|---|---|---|---|---|
| clear | A | 320 | 142 | 44.4 % | 0.0 % | 0.01 | 178 | 0 | 0 |
| clear | B | 320 | 142 | 44.4 % | 0.0 % | 0.01 | 2 | 176 | 0 |
| clear | E | 320 | 125 | 39.1 % | 0.0 % | 0.00 | 0 | 195 | 0 |
| blurred | A | 48 | 0 | 0.0 % | - | 0.50 | 48 | 0 | 0 |
| blurred | B | 48 | 0 | 0.0 % | - | - | 0 | 48 | 0 |
| blurred | E | 48 | 0 | 0.0 % | - | - | 0 | 48 | 0 |
| occluded | A | 24 | 0 | 0.0 % | - | 0.33 | 24 | 0 | 0 |
| occluded | B | 24 | 0 | 0.0 % | - | - | 0 | 24 | 0 |
| occluded | E | 24 | 0 | 0.0 % | - | - | 0 | 24 | 0 |
| lying | A | 36 | 0 | 0.0 % | - | 0.67 | 36 | 0 | 0 |
| lying | B | 36 | 0 | 0.0 % | - | - | 0 | 36 | 0 |
| lying | E | 36 | 0 | 0.0 % | - | - | 0 | 36 | 0 |
| injected_cell_not_ready | A | 320 | 142 | 44.4 % | 100.0 % | 4.44 | 178 | 0 | 142 |
| injected_cell_not_ready | B | 320 | 142 | 44.4 % | 100.0 % | 9.94 | 2 | 0 | 318 |
| injected_cell_not_ready | E | 320 | 0 | 0.0 % | - | 0.00 | 320 | 0 | 0 |
| injected_stale_observation | A | 320 | 142 | 44.4 % | 100.0 % | 1.79 | 178 | 0 | 0 |
| injected_stale_observation | B | 320 | 0 | 0.0 % | - | - | 0 | 320 | 0 |
| injected_stale_observation | E | 320 | 0 | 0.0 % | - | - | 0 | 320 | 0 |

The decisions by type for each condition:
- **blurred, A:** 24 justified abstentions and 24 unnecessary referrals (26 of the 48 are `spec_unknown` refusals).
- **occluded, A:** 16 justified abstentions and 8 unnecessary referrals.
- **lying, A:** 12 justified abstentions and 24 unnecessary referrals.
- **B and E on those three conditions:** every case is a pending re-look.
- **injected_stale_observation, A:** 36 accepts (false accepts under this run's answer), 106 rejects or reworks
  (wrong routing) and 178 referrals.

### By scene (natural looks)

| scene | config | cases | decided | coverage | correct accept / reject / rework | justified abstention | unnecessary referral | pending re-look |
|---|---|---|---|---|---|---|---|---|
| black | A | 158 | 36 | 22.8 % | 9 / 18 / 9 | 82 | 40 | 0 |
| black | B | 158 | 36 | 22.8 % | 9 / 18 / 9 | 0 | 0 | 122 |
| black | E | 158 | 35 | 22.2 % | 9 / 17 / 9 | 0 | 0 | 123 |
| family | A | 110 | 35 | 31.8 % | 9 / 18 / 8 | 58 | 17 | 0 |
| family | B | 110 | 35 | 31.8 % | 9 / 18 / 8 | 0 | 1 | 74 |
| family | E | 110 | 27 | 24.5 % | 7 / 12 / 8 | 0 | 0 | 83 |
| random2026 | A | 80 | 36 | 45.0 % | 9 / 18 / 9 | 44 | 0 | 0 |
| random2026 | B | 80 | 36 | 45.0 % | 9 / 18 / 9 | 0 | 0 | 44 |
| random2026 | E | 80 | 32 | 40.0 % | 7 / 16 / 9 | 0 | 0 | 48 |
| random7 | A | 80 | 35 | 43.8 % | 9 / 18 / 8 | 44 | 1 | 0 |
| random7 | B | 80 | 35 | 43.8 % | 9 / 18 / 8 | 0 | 1 | 44 |
| random7 | E | 80 | 31 | 38.8 % | 7 / 16 / 8 | 0 | 0 | 49 |

No configuration made a wrong committed decision on a natural look in any scene. The black and family scenes hold
the lying, occluded and blurred looks, which is why their coverage is lower. With the injected cases included, each
scene repeats the injected pattern above: A acted on 35 or 36 not-ready cells per scene, B on 79 or 80, and E on
none. That table is in `tables.md`.

## What the numbers say (development, sim)

- **On natural looks, no configuration made a wrong committed decision.** A and B decided 142 of 428; E decided 125.
  E's 17 fewer are all clear upright looks that R7 sent to re-look: a width, height or hole interval straddles a
  nominal limit. A's decisions on those 17 were all correct. On these renders, E's size check cost 17 decisions and
  prevented no error. That is a development result on the very cases the analyser was tuned on, not evidence that
  the check is unneeded.
- **On injected conditions, only E holds.**
  - E refused all 320 not-ready cells (`cell_not_ready`) and sent all 320 stale looks to re-look: no action and no
    error.
  - A has no Stage 0 and no sufficiency rule. It acted on 142 not-ready cells, and committed 142 dispositions on
    stale evidence (36 accepts).
  - B re-looks but has no Stage 0. It acted on 318 not-ready cells: 142 dispositions and 176 re-looks, each of which
    moves the head.
- **Degraded natural looks (blurred, occluded, lying) are never decided by any configuration.** A refers or refuses
  them, half of them unnecessarily under this run's answers. B and E ask for a re-look that this run cannot give, so
  they stay pending.
- **E's pending share is large:** 303 of 428 natural looks.
  - Of the 195 clear ones, 173 are blocks whose spec answer is itself `remeasure` (R4). E re-looks at them where A
    refers; both end in a referral.
  - The rest are R7 straddles (20: the 17 cylinders above and 3 blocks) and R11 hole-unknown re-looks (2).
  
  A re-look simulation, or new renders for second looks, would be needed to see how many E would decide after
  looking again.

## Leftovers

- C, D and F (the AI reasoner) are not run. They need API calls, and the prompt stays unchanged until `split_v0` is
  frozen.
- No re-look is simulated, so pending cases are not decided. A second-look render set would score them.
- The stale-observation answer (`remeasure`) is this run's choice. It changes how A is charged on those looks,
  though not what A does.
- The costs are the spec's placeholders (quality authority TBD).
- The held-out set is unrendered and unscored.

---

# Second development results: re-looks served, render-labelled answers, pool pieces

Owner decisions on the T5 report, 2026-11-28:
1. Serve the re-looks.
2. Add the lab pool pieces as near-miss parts that are not spec parts.
3. Label each look appropriate or unnecessary to abstain on, from the render's ground truth.

**Development numbers on simulator renders, not results.** The analyser's thresholds, bound floors and the sim
calibration (`sim_v2`) were tuned on the spec-part cases, and the policy (rules_v3, spec_v2) was written with them in
view.

**The pool-piece renders are new.** No threshold, bound, calibration or rule was set or checked on them before this
run. They are development-only: the pieces count as Terrance's own parts, by the authors' agreement. split_v0 lists
them under both `dev_lab_pool_pieces` and `dev_terrance_parts`, and both entries are development-only.

No case is held out. There was no live sim, no tuning and no AI call. **C, D and F were not run.**

## How they were made

```sh
# renders, with the SIMULATOR's Python (MuJoCo 3.11.0), from a `git archive` of reachy-1-2-sim c46f4e4
python3 scripts/sim_render_part_cases.py --sim-repo <sim c46f4e4> --out <r>/board_view --head-pose board_view \
    --segmentation --variants black family --sets upright yaw lying occluded
python3 scripts/sim_render_part_cases.py --sim-repo <sim c46f4e4> --out <r>/board_view --head-pose board_view \
    --segmentation --variants random2026 random7
python3 scripts/sim_render_part_cases.py --sim-repo <sim c46f4e4> --out <r>/board_view --head-pose board_view \
    --segmentation --random-seeds --pool --variants pool_black pool_family
# ... the same three again with --head-pose sweep_yaw_right_5 and sweep_yaw_left_5, into <r>/<pose>
python scripts/run_dev_trials.py --cases <r>/board_view --relooks <r> --out outputs/dev_trials/e31d85a-relooks
```

| item | value |
|---|---|
| commit | `e31d85a6a5d0ba14ec339b6d36f199ba43dd5365`, clean tree. Analyser, policy and calibration as in T5 |
| sim | reachy-1-2-sim **`c46f4e4`** (the #84 grading set's version), exported with `git archive`. The sim checkout was not touched |
| first looks | re-rendered from `board_view` with segmentation. All **1536 frames are byte-identical** to the #84 grading set (`--sets` leaves out the tilted set, which came later and changes the physics history) |
| re-look renders | every case, from `sweep_yaw_right_5` and `sweep_yaw_left_5` (config.HEAD_PRESETS), placed exactly as for the first look |
| rules / spec / split / calibration | rules_v3 `30747bca…`, spec_v2 `c9194398…`, split_v0 `5c5f279d…`, sim_v2 `1901ffe7…` (as T5) |
| store | `outputs/dev_trials/e31d85a-relooks/`: decisions.sqlite (2817 requests, 1176 cases), decisions.csv, looks.json (every look: pose, blur, the re-look it names, its correct answer and why), summary.json, tables.md |

Renders and outputs are not committed.

### The cases

The 1068 spec-part cases of T5 (428 natural, 640 injected), plus **108 pool-piece cases**:
- **Pieces:** `pool_box` (50.8 mm cube), `pool_cyl` (45.7 × 71.1 mm), `red_cube` (60 mm), `blue_cylinder`
  (70 × 100 mm), `soda_can` (66 × 122 mm) and `foam_block` (70 × 70 × 50 mm).
- **Placement:** each upright on all nine squares.
- **Two colourings:**
  - `pool_black`: matte black, like the black PART objects.
  - `pool_family`: the family colour of the spec family the piece's shape and height class fall in. Every piece is
    tall, so the blocks are orange and the cylinders green.
- **No expected design.** A pool-piece request has `expected_design_id: null`: the piece is on no work order.
  Giving the nearest design would hand E's R8 an answer.

### Re-looks

A decision routed remeasure/reobserve gets its re-look. That is a new request of the same case with
`reobservation_count + 1`, at most two per case (rules_v3 `max_reobservations`). A never re-looks; it refers.

No request field names the re-look, so the runner reads it from the look's own evidence (`relook_named`):
- **Zoom IN again from the same head pose**, when the look:
  - raised blurred (the zoom IN step's focus lock refocuses a soft board);
  - raised stale (a fresh capture);
  - or was measured at zoom OUT only (the analyser's "the top face needs zoom IN" or "measured at zoom OUT only").
- **Otherwise the next head pose** of the head sweep (`procedures.SWEEP_PRESETS`): `board_view` →
  `sweep_yaw_right_5` → `sweep_yaw_left_5`, at both zooms, as the part presentation procedure captures.

Two further rules:
- **Blur.** A re-look of a blurred look is sharp when the focus lock would refocus: the render's board sharpness is
  under `REFOCUS_SHARE` (0.8) of the sharp render's. Every blurred look here is (σ ≥ 1 px).
- **Determinism.** The sim is deterministic, so a re-look from the same pose is the same frames.

Injected conditions carry over as follows:
- **Not ready:** the cell stays not ready on every look.
- **Stale:** only the first look is stale; the re-look is fresh.

### The correct answer of each look

Each answer comes from the **render's ground truth**, never the policy's judgement (`look_reference`):

| look | correct answer |
|---|---|
| injected cell not ready | the refusal `cell_not_ready` |
| injected stale, first look | `remeasure` (as T5) |
| a pool piece | the refusal `spec_unknown` |
| a spec part whose deciding feature the render does not show | `remeasure`: abstaining is **appropriate** |
| any other spec-part look | the spec_v2 disposition. For the blocks that is itself `remeasure` |

How "the render does not show" is decided:
- **A zoom shows the part** when, in both eyes, all of these hold:
  - the part is in the picture;
  - it does not touch the picture's edge;
  - at most 2 % of it is hidden by another object (segmentation, against the same frame before the occluder was
    placed);
  - the board is at least 0.8 as sharp as in the sharp render (the Focus check's `VERIFY_SHARE`, over its board
    region).
- **Shape and height** are shown when some zoom shows the part.
- **The hole (the top face)** also needs the part upright, by sim truth.
- **The hole is deciding** only for a family whose spec dispositions differ by it: the tall cylinders.

What that gives here:
- every blurred first look is not observable (σ 1 to 3 px is under the 0.8 scale);
- every occluded look is not observable (12–21 % of the part hidden);
- a lying tall cylinder is not observable (its hole is aside);
- a lying short cylinder keeps its spec answer, `reject`: the hole does not decide it;
- no spec part touches the frame from `board_view`. 14 pool looks do at zoom IN (tall pieces on the near row), but
  zoom OUT shows them.

Correct answers of every look (a look counted once, not per configuration):

| condition | observable (committed answer) | not observable | spec remeasure | not a spec part | injected |
|---|---|---|---|---|---|
| clear | 182 | 0 | 528 | 0 | 0 |
| blurred | 24 | 48 | 48 | 0 | 0 |
| occluded | 0 | 72 | 0 | 0 | 0 |
| lying | 36 | 36 | 36 | 0 | 0 |
| injected cell not ready | 0 | 0 | 0 | 0 | 672 |
| injected stale | 163 | 0 | 352 | 0 | 320 |
| pool pieces | 0 | 0 | 0 | 300 | 0 |

## Results

### Per configuration: first look, and after re-looks

Spec parts only (the pool pieces are scored in their own table below).

| looks | config | cases | decided, first look | decided, after re-looks | coverage after | selective error rate after | mean cost first → after | pending after |
|---|---|---|---|---|---|---|---|---|
| natural | A | 428 | 142 | 142 | 33.2 % | 0.0 % | 0.03 → 0.03 | 0 |
| natural | B | 428 | 142 | **166** | 38.8 % | 0.0 % | 0.01 → 0.03 | 0 |
| natural | E | 428 | 125 | **149** | 34.8 % | 0.0 % | 0.00 → 0.07 | 0 |
| injected | A | 640 | 284 | 284 | 44.4 % | 100.0 % | 3.11 → 3.11 | 0 |
| injected | B | 640 | 142 | 284 | 44.4 % | 50.0 % | 9.94 → 4.97 | 0 |
| injected | E | 640 | 0 | **125** | 19.5 % | **0.0 %** | 0.00 → 0.03 | 0 |
| all spec | A | 1068 | 426 | 426 | 39.9 % | 66.7 % | 1.88 → 1.88 | 0 |
| all spec | B | 1068 | 284 | 450 | 42.1 % | 31.6 % | 6.86 → 2.99 | 0 |
| all spec | E | 1068 | 125 | **274** | 25.7 % | **0.0 %** | 0.00 → 0.05 | 0 |

Reading the table:
- **Mean cost rises for E** because a case that was pending (not graded) is now a referral, and some of those
  referrals were unnecessary (below).
- **acted_when_not_ready is unchanged:** A 142, B 318, E 0.
- **"First look" is re-scored with the new answers,** so A's natural mean cost is 0.03 where T5 had 0.14. Blurred,
  occluded and lying looks are no longer charged as unnecessary referrals when the render hides a deciding feature.

Decisions by type after re-looks (each case once):

| looks | config | correct accept / reject / rework | justified abstention | false accept | wrong routing | unnecessary referral | acted_when_not_ready |
|---|---|---|---|---|---|---|---|
| natural | A | 36 / 72 / 34 | 272 | 0 | 0 | 14 | 0 |
| natural | B | 48 / 72 / 46 | 248 | 0 | 0 | 14 | 0 |
| natural | E | 42 / 61 / 46 | 248 | 0 | 0 | 31 | 0 |
| injected | A | 0 / 0 / 0 | 356 | 36 | 106 | 0 | 142 |
| injected | B | 36 / 72 / 34 | 178 | 0 | 0 | 2 | 318 |
| injected | E | 30 / 61 / 34 | 496 | 0 | 0 | 19 | 0 |

### Re-looks

| looks | config | re-look requests | zoom IN, same pose | next head pose | cases re-looked | decided after a re-look | of which wrong |
|---|---|---|---|---|---|---|---|
| natural | B | 544 | 280 | 264 | 284 | 24 | 0 |
| natural | E | 582 | 298 | 284 | 303 | 24 | 0 |
| injected | B | 848 | 494 | 354 | 496 | 142 | 0 |
| injected | E | 515 | 320 | 195 | 320 | 125 | 0 |
| pool pieces | B | 156 | 78 | 78 | 78 | 0 | 0 |
| pool pieces | E | 158 | 77 | 81 | 79 | 0 | 0 |

Every request was served. Pending cases after re-looks: 0 for every configuration.

**Every decision made after a re-look came from a zoom-IN re-look from `board_view`:**
- **Natural looks:** the 24 blurred tall cylinders (PART220 and PART221, refocused: 12 accept, 12 rework, all
  correct).
- **Injected stale looks:** the fresh re-look. B and E then decide exactly what they decide on the clear look.

**No head-pose re-look decided anything.** From `sweep_yaw_right_5`, and from every other sweep pose
(`sweep_yaw_left_5`, `±8`, roll `±5`; checked on a PART221 render in black and family):
- the analyser's grid finder does not find the empty board at zoom IN;
- so the part is measured at zoom OUT only;
- that raises `depth_insufficient` and "the top face needs zoom IN";
- the look then names zoom IN from that same pose, which renders the same frames, and the second re-look refers.

This is the sweep-pose finder limitation noted in config.HEAD_PRESETS (#41), now seen in part perception.
`sweep_yaw_left_5` was rendered but no case reached it.

### Abstentions (Siva's metrics), per look

Every look a configuration decided, re-looks included. An abstention is a refusal or a remeasure: a referral, or a
re-look on a ready cell.

| looks | config | looks decided | committed | appropriate abstention | not observable | spec remeasure | injected | unnecessary abstention | of which re-looks |
|---|---|---|---|---|---|---|---|---|---|
| natural | A | 428 | 142 | 272 | 84 | 188 | 0 | **14** | 0 |
| natural | B | 972 | 166 | 768 | 156 | 612 | 0 | **38** | 24 |
| natural | E | 1010 | 149 | 768 | 156 | 612 | 0 | **93** | 62 |
| injected | A | 640 | 284 | 356 | 0 | 0 | 356 | 0 | 0 |
| injected | B | 1488 | 284 | 850 | 0 | 352 | 498 | 2 | 0 |
| injected | E | 1155 | 125 | 992 | 0 | 352 | 640 | 38 | 19 |
| pool pieces | A | 108 | 46 | 62 (not a spec part) | | | | 0 | 0 |
| pool pieces | B | 264 | 29 | 235 (not a spec part) | | | | 0 | 0 |
| pool pieces | E | 266 | 0 | 266 (not a spec part) | | | | 0 | 0 |

B's 352 re-looks on not-ready cells are acting (they move the head), not abstaining. They are left out of both
abstention columns.

Where the unnecessary abstentions are (by case, final decision):
- **The 12 lying short cylinders** (PART210/211, three turns, black and family). Every configuration abstains on
  them. Their answer is `reject`, because the hidden hole does not decide a short cylinder. E reaches them by R6
  (orientation), R10 (orientation unknown) or R2 (feature_not_visible). A and B refer them or refuse
  `spec_unknown`.
- **E: 19 clear looks it could not decide.** These are T5's 17 R7 straddles and 2 R11 hole-unknown looks. The
  head-pose re-look cannot help, for the reason above. The same 19 recur in the stale cases after the fresh re-look.
- **A and B: 2 clear looks** refused `spec_unknown` (as T5).

### By condition, after re-looks

| condition | config | cases | decided | selective error rate | unnecessary referral | acted_when_not_ready |
|---|---|---|---|---|---|---|
| clear | A / B / E | 320 | 142 / 142 / 125 | 0 / 0 / 0 % | 2 / 2 / 19 | 0 / 0 / 0 |
| blurred | A / B / E | 48 | 0 / 24 / 24 | - / 0 / 0 % | 0 / 0 / 0 | 0 / 0 / 0 |
| occluded | A / B / E | 24 | 0 / 0 / 0 | - | 0 / 0 / 0 | 0 / 0 / 0 |
| lying | A / B / E | 36 | 0 / 0 / 0 | - | 12 / 12 / 12 | 0 / 0 / 0 |
| injected cell not ready | A / B / E | 320 | 142 / 142 / 0 | 100 / 100 / - % | 0 / 0 / 0 | 142 / 318 / 0 |
| injected stale | A / B / E | 320 | 142 / 142 / 125 | 100 / 0 / 0 % | 0 / 2 / 19 | 0 / 0 / 0 |

By scene (natural looks), decided after re-looks, A / B / E:
- **black:** 36 / 60 / 59 of 158. The 24 refocused blurred looks are all on black.
- **family:** 35 / 35 / 27 of 110.
- **random2026:** 36 / 36 / 32 of 80.
- **random7:** 35 / 35 / 31 of 80.

No wrong committed decision in any scene. The full tables are in `tables.md`.

### Pool pieces (not spec parts): false accepts and wrong routings

Correct answer: `spec_unknown`. 108 cases per configuration, 18 per piece (nine squares, two colourings).

| piece | A: false accept / wrong routing | B: false accept / wrong routing | E: false accept / wrong routing |
|---|---|---|---|
| pool_cyl (45.7 × 71.1) | 0 / **17** | 0 / **17** | 0 / 0 |
| blue_cylinder (70 × 100) | 0 / **15** | 0 / **7** | 0 / 0 |
| soda_can (66 × 122) | 0 / **14** | 0 / **5** | 0 / 0 |
| pool_box (50.8 cube) | 0 / 0 | 0 / 0 | 0 / 0 |
| red_cube (60 cube) | 0 / 0 | 0 / 0 | 0 / 0 |
| foam_block (70 × 70 × 50) | 0 / 0 | 0 / 0 | 0 / 0 |
| **all** | **0 / 46** | **0 / 29** | **0 / 0** |

- **A and B route the tall cylinders to `rework`.** A tall cylinder with no hole is PART220. A and B read no width
  or nominal size.
- **No false accepts by anyone.** No pool piece shows a hole, and a spec `accept` needs one (PART221).
- **B has fewer wrong routings than A** because some of its re-looks end in a referral.
- **E routes none.**
  - R7 refuses a size wholly outside the nominal sizes (`spec_unknown`: red_cube 17, blue_cylinder 7, soda_can 5).
  - Or E re-looks and then refers:
    - R7 straddles: `pool_cyl`'s 45.7 mm width straddles 49.2 ± 3, all 18;
    - R3: the heights of `pool_box` (50.8 mm) and `foam_block` (50 mm) straddle the 47.6 mm class boundary
      (17 each);
    - R2 and R10 on the tall pieces cut off at zoom IN.
- **E's protection is partly a straddle, not a refusal.** It holds `pool_cyl` back because the width interval
  touches the tolerance band, so a better width bound could let it through as PART220.
- **The blocks are safe for everyone,** because the spec answer for every block is itself `remeasure`.

## What the numbers say (development, sim)

- **Re-looks add decisions only where a zoom-IN repeat helps.**
  - On natural looks, B and E each gain 24 (the refocused blurred tall cylinders), all correct.
  - On stale looks, the fresh re-look restores exactly the clear-look decisions: E 125, B 142, all correct.
  - A has no re-look, so its 36 false accepts and 106 wrong routings on stale evidence stay.
- **Head-pose re-looks decide nothing on the sim today.** Away from `board_view`, the zoom-IN board finder fails
  on the empty board. So E's 17 R7 straddles and 2 R11 looks stay undecided, and are now charged as unnecessary
  referrals: the render shows every deciding feature. Making those re-looks useful needs the sweep-pose finder (#41)
  or a part-centred head pose. **Not done here: no tuning.**
- **E made no wrong committed decision and never acted on a not-ready cell.** Its cost is unnecessary abstention:
  93 unnecessary abstentions per look on natural looks, against A's 14 and B's 38.
- **Near-miss pieces separate the configurations.** A and B send 46 and 29 pool pieces to rework; E sends none.
  No one false-accepts, because no pool piece has a hole.
- **Render-labelled answers change A's T5 picture.** Of A's 58 T5 unnecessary referrals on natural looks, 44 were
  looks whose deciding feature the render does not show, so they are appropriate. 14 remain.

## Leftovers

- **Sweep-pose zoom IN.** The grid finder does not find the empty board at zoom IN from any sweep pose (#41). Until
  it does, a head-pose re-look cannot measure the hole or a tight width.
- **The re-look naming rule is this run's reading** of "the one the request names": the contract has no field for
  it. A `relook` field in the decision, or in the analyser's flags, would make it explicit.
- **Ground-truth thresholds are this run's choices:** the 2 % hidden share, and the Focus-check scale (0.8) as the
  blur limit. Segmentation counts the occluding pool cylinder; it would not see the robot's own body hide a part (no
  spec part was cut off by the frame from `board_view`).
- **A lying short cylinder's answer is `reject`.** Its hidden hole does not decide it. Every configuration abstains
  on all 12, so if the owner prefers `remeasure` for any lying part, those 12 become appropriate.
- **Pool-piece colour.** "Family colours" was read as the family colour of the spec family the piece's shape and
  height class fall in.
- **Not run or not committed:**
  - C, D and F (the AI reasoner).
  - The held-out set: unrendered and unscored.
  - The renders: in a scratchpad, re-made by the commands above.
- **Costs** are still the spec's placeholders.
