# First development results on the sim renders (#80)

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
