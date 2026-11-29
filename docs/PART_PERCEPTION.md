# Part perception for the PART set (#84)

Status: **sim only.** Every number here was measured on rendered frames. Nothing was measured on the robot or on a
printed part. The Part presentation procedure is in `docs/DATA_CAPTURE.md`.

## What it produces

The `observation` block of a `disposition_decision.v1` request (#81): `kind`, `height_mm` and `width_mm` (each with
a bound), `hole` (state, and diameter with a bound), `orientation`, six `sufficiency` flags, the capture bundle's
name and SHA-256, and `colour`.

Code: `perception/part_geometry.py` (lens, board pose, outline, solid fit), `part_hole.py`, `part_colour.py`,
`part_perception.py` (the whole analysis) and `part_viewer.py` (the viewer's routes). It runs offline
(`scripts/analyze_capture_bundle.py <part>.zip --reference <empty>.zip`) and in the viewer (*Analyze part*, then
the decision panel's input *part analysis*). Nothing in it can command the robot.

## Method

1. **Board pose per eye and zoom**, from the grid in the **empty-board run** at the same zoom. No neck angle, camera
   mount or stereo calibration enters a part's size. The near row is often clipped by the robot's chest, so corners
   that do not fit are dropped; a fit worse than 1 px is refused. The squares are 127 mm in the sim and 129 mm
   (5.08 in) on the lab board: the wrong one costs about 1 px.
2. **Finding the part:** what changed on the board against that run (largest difference over the three channels),
   with cast shadows removed. No detector, so no PART classes are needed.
3. **Size and shape:** a box, an upright cylinder and a lying cylinder, each standing on the board, are fitted to
   the outlines of both eyes and both captures at zoom IN. The best must explain the outline, and the other shape
   must fit clearly worse; otherwise kind and orientation are `unknown`. Zoom OUT is only a cross-check. Since
   2026-11-28 the fit is the robust one (`silhouette-solid-fit.v2`, "Robust solid fit" below).
4. **Hole:** the fitted top face is rectified to millimetres and tested for a circle with an edge around most of it
   and the face just outside. Top face only: through and blind cannot be told apart from one view.
5. **Colour:** CIELAB median over the part's pixels, clipped ones left out, white-balanced to the board's unclipped
   white. `reliable` is false when that white is not visible, the lighting check fails, or more than half of the
   part's pixels are clipped.

### A difference from the issue's formula

#84 names *height = object pixel height × stereo depth ÷ focal length*. At `board_view` the cameras look about
16° off straight down at r2c2, so a part's pixel height is mostly its **top face**; its height adds only about 0.3 px
per mm at zoom IN. The fit is the same pinhole relation with the view's angle included. Depth comes from the board:
its pose in each eye, and the part standing on it. Stereo matching is not used, because the flat faces have little
or no texture to match.

### Colour is never a geometry input

Every geometry step uses only the largest difference, or gradient, over the three channels, and nothing reads which
channel was largest. A test reorders the channels of every picture: the colour changes, while kind, orientation, hole,
height and width stay the same.

### Orientation

The owner's definition (2026-11-28), also in the contract's `Observation` docstring:

| value | the part |
|---|---|
| `upright` | rests on its end face, **at any turn about the vertical**. That turn is yaw, not an orientation. |
| `lying` | rests on a side face. |
| `rotated` | is **tilted**: it rests on no face (leaning on an edge, or propped). |
| `unknown` | was not told. |

The analyser reports `rotated` **only when it can tell a tilt, and today it cannot**: it fits no tilted solid. A
tilted part explains none of the fitted solids, so it is `unknown` (with `occluded` and `feature_not_visible`), and
`rotated` is never reached by elimination. What it can tell: `upright` is a square or round footprint with its axis
vertical, at any turn about it; `lying` is a non-square footprint or a horizontal cylinder. A block with three equal
sizes could not be told lying from upright; none of the PART designs is a cube.

Checked on the sim: 24 tilted cases (six designs leaning 30° and 45° on an edge, black and family scenes, rendered
with `sim_render_part_cases.py`'s tilted set at reachy-1-2-sim `a720f6b`): `unknown` 24, never `upright`, `lying` or
`rotated`. The best solid's cost was 0.43 or more against the limit 0.16. Turned parts (yaw 20° and 45°) are `upright`
in all 32 turned cases (four blocks, two turns, four scenes).

The operator's orientation label is **not** copied into a perceived observation (the decision panel's rule: typed
values are not perceived). It goes into `ground_truth.json` for grading.

### Sufficiency flags

| flag | raised when |
|---|---|
| `blurred` | the outline's edge is over 2.2 px wide, or the board is under half as sharp as in the reference |
| `occluded` | no solid explains the outline, other things on the board changed, the part moved between captures, or it is cut off by the frame |
| `stale` | the eyes' frames are over 500 ms apart, or two captures carry the same frames |
| `lens_unverified` | a capture's zoom read-back is not the zoom asked for, or the viewer's lens warning |
| `depth_insufficient` | no lens model, no board pose, no outline in both eyes, a moved head, over 30% of the outline against dark tape, OUT only, or a height bound over 12 mm |
| `feature_not_visible` | orientation is not `upright`, or the top face is not in the picture |

## Sim grading (2026-11-28)

**How:** `scripts/sim_render_part_cases.py` renders each case with the sim's own world, renderer, lens distortion and
zoom model (reachy-1-2-sim `c46f4e4`, MuJoCo 3.11.0, macOS arm64, measured calibration, `gaze.BOARD_VIEW`) and
writes the sim's `truth.v1`. `scripts/grade_part_perception.py` builds each bundle with the viewer's own
`CaptureRun`, analyses it and compares. No live server was involved.

```sh
python3 scripts/sim_render_part_cases.py --sim-repo ../reachy-1-2-sim --out /tmp/part_cases   # the sim's Python
python scripts/grade_part_perception.py --cases /tmp/part_cases --json results.json            # this project's
```

**These are development numbers, not held-out ones.** The thresholds and both bound floors were set on these cases:
all eight designs upright, clear view, plus turned, lying, occluded and artificially blurred ones. The proposed
held-out combinations of `split_v0.yaml` (a lying holed block, a tall cylinder partly occluded, a defocused short
part) were never rendered or graded. The same frames repeat for the two captures, because the sim has no noise, so
the "between captures" part of a bound is zero here and will not be on the robot.

### Height, hole and orientation: black print and two randomised draws (seeds 2026 and 7)

240 upright cases: each design on all nine squares, plus the four blocks turned 20° and 45° on r2c2, in each scene.

| measure | result |
|---|---|
| kind (block or cylinder) | 240 / 240 right |
| orientation | 240 / 240 `upright` |
| height class (short or tall) | 240 / 240 right |
| height error, mm | mean −2.0 (reads short); median 1.8, 95th percentile 4.2, largest 6.0 |
| height bound | holds the truth in 228 / 240 (95.0 %); median ± 4.3 mm, largest ± 4.9 |
| width error, mm | median 0.2, 95th percentile 1.0, largest 1.9; bound (median ± 2.3) holds 240 / 240 |
| holed parts | `present` 120 / 120 |
| solid parts | `absent` 119 / 120, `unknown` 1, never `present` |
| hole diameter (true 25.4 mm) | reads 1.2 mm wide on average, largest error 1.8; bound holds 120 / 120 (before the 2026-11-28 rim fix; see below) |
| flags raised on these clear views | none |

The height bias is similar on all three rows (−1.9, −2.3, −1.6 mm). These numbers are the UNCORRECTED ones; a
simulator-only correction was added afterwards (see "Measurement calibration (sim, v1)"). It says nothing about the
real lens, and a robot capture is never corrected.

### The other development cases (black and family scenes)

| cases | result |
|---|---|
| lying (36: six designs, three turns, two scenes) | `lying` 24, `unknown` 12, **never `upright`**; `feature_not_visible` on all 36. Kind wrong in 2 (PART211 end-on, called a block). Height, when measured (24): median error 0.8 mm, largest 5.5; bound holds 23 |
| a pool cylinder in front of the part (24, no tall cylinder) | `occluded` 24 / 24 |
| tall parts blurred with a Gaussian, σ 1 to 3 px (48) | `blurred` 48 / 48 |

The blur cases are synthetic: the sim renders no defocus.

### Colour: family and randomised scenes

80 upright and turned cases per scene. The expected name is the family's (yellow, orange, blue for the dusty-blue
grey, green).

| scene | name right | `reliable` | right among `reliable` |
|---|---|---|---|
| family | 68 / 80 | 53 | 49 / 53 (92 %) |
| random, seed 2026 | 69 / 80 | 58 | 55 / 58 (95 %) |
| random, seed 7 | 64 / 80 | 58 | 50 / 58 (86 %) |

- Most misses are **orange called brown** and **dusty blue called grey**. A tall part's median is mostly its unlit
  sides once the clipped top is left out. The sim's own reference puts the blue's side faces at chroma 10, under
  the grey limit of 11. The naming limits are generic and were not moved to fit the family colours.
- About 60 % of the yellow and orange top pixels are clipped in the sim; over half clipped means not `reliable`.
- Against the sim's rendered reference table (clipped pixels kept, no white balance, so like with like), the median
  distance is ΔE76 13.6 to 15.1 per scene, with single placements up to 51. The reference mixes lit tops and dim sides over
  every square, so one placement can sit far from it. On black it is 2.2 (largest 5.0).

### What configuration E does with these measurements

Each upright look (all eight designs on all nine squares, 72 per scene) is run through E as a first look at a healthy
cell, with the expected design given and no twin block (`grade_part_perception.py` reports both spec versions on the
same looks). **Development numbers: the cases below are the ones the analyser was tuned on; no held-out case.**

| scene | E decided, spec_v1 (height ± 5 mm) | E decided, spec_v2 (height ± 8 mm, default) |
|---|---|---|
| black | 1 / 72 | **28 / 72** (28 of the 36 the spec decides) |
| family | 1 / 72 | **14 / 72** (14 / 36) |
| random, seed 2026 | 1 / 72 | **13 / 72** (13 / 36) |
| random, seed 7 | 1 / 72 | **14 / 72** (14 / 36) |

"Decided" is accept, reject or rework. The four block designs' spec disposition is itself `remeasure`, so at most 36
of 72 can be decided; E reached that `remeasure` by R4 in 28, 18, 19 and 18 of the other 36. Every decision matched
the spec (no wrong accept, reject or rework). On the turned blocks (8 per scene) E decided none: their spec answer is
`remeasure`. spec_v1 reproduces the earlier 1 / 72 exactly.

What still sends a look to `remeasure/reobserve` by R7 under spec_v2 (one look can count more than once):

| scene | height straddles | width straddles | hole diameter straddles |
|---|---|---|---|
| black | 5 | 7 | 8 |
| family | 7 | 16 | 35 |
| random, seed 2026 | 7 | 16 | 35 |
| random, seed 7 | 7 | 18 | 35 |

- The **hole diameter** was the main cause in the coloured scenes: it read about 1.2 mm wide, and its bound against
  the ± 4 mm tolerance left little room. That was a bug, fixed below. **Width** (± 3 mm against a bound of about
  ± 2.3) is next.
- Two looks (PART220 on r3c3, family and seed 7) were refused `spec_unknown` by R5: a tall cylinder with the hole
  `unknown` and no sufficiency flag matches two dispositions (accept, rework). Under rules_v3 (owner, 2026-11-28),
  R11 re-looks at them instead (remeasure/reobserve, then refer after two looks); nothing else of the 428 graded looks
  changes.

### Why the coloured scenes decided half as often as black (investigated 2026-11-28)

Under spec_v2 and rules_v3, E decided 28 / 72 on black and 13 to 14 / 72 in the coloured scenes. Per measurement
(upright cases, mm, mean ± standard deviation of the error):

| scene | height | width | hole diameter (bound, median) | before the fix |
|---|---|---|---|---|
| black | −2.02 ± 0.97 | +0.16 ± 0.38 | +0.36 ± 0.42 (2.4) | +0.87 ± 0.42 (2.8) |
| family | −1.94 ± 1.17 | +0.30 ± 0.39 | +0.56 ± 0.16 (2.4) | +1.35 ± 0.28 (3.6) |
| random, seed 2026 | −1.90 ± 1.08 | +0.28 ± 0.38 | +0.54 ± 0.17 (2.4) | +1.32 ± 0.27 (3.6) |
| random, seed 7 | −1.93 ± 1.40 | +0.26 ± 0.46 | +0.54 ± 0.19 (2.4) | +1.36 ± 0.27 (3.6) |

Height is the same in every scene. Most of the gap came from the hole diameter. It was a bug, now fixed:

- **The cause.** The hole test scores each candidate circle by the step across it. Each angle's step is capped at
  6 × the noise threshold, so that a few strong angles cannot carry a circle. On a pale or bright top face every angle
  of the rim exceeds that cap, so the profile over radius is a **flat plateau**. The rim was placed in the middle of
  the band within 80 % of the peak, and that band ran out along the plateau. A coloured part read about 0.8 mm wider,
  with a bound about 0.8 mm wider, than a black one. 35 of 36 holed coloured parts then straddled the ± 4 mm
  tolerance, against 8 on black.
- **The fix** (`part_hole.py`): the cap still chooses the circle, and the rim's band is placed on the uncapped profile.
  On a synthetic bore at four face brightnesses the old code read 26.0 to 26.8 mm (bound 2.4 to 3.2); it now reads
  26.0 mm (bound 2.4) at all four (`test_the_hole_reads_the_same_rim_whatever_the_faces_contrast`). Nothing was fitted
  to the palette: the fix is the same for every brightness.
- **E after the fix:** black **30**, family **20**, seed 2026 **17**, seed 7 **17** of 72. Hole-diameter straddles drop
  from 8 / 35 / 35 / 35 to 2 / 0 / 0 / 0. Hole presence is unchanged: present 36 / 36 on holed parts in every scene.

**What is left: width on bright cylinders.** The remaining gap is width. Coloured cylinders read +0.34 to +0.49 mm
wide against +0.20 to +0.32 on black. With a bound of about ± 2.3 against the ± 3 mm tolerance, any error over about
0.7 mm straddles. That happens on 12 to 18 cylinders per coloured scene, against 5 on black. By the part's colour
(upright cylinders, all scenes):

| colour | n | width error | over 0.7 mm | outline edge width |
|---|---|---|---|---|
| black | 36 | +0.26 | 5 | 1.04 px |
| blue | 54 | +0.30 | 12 | 1.05 px |
| orange | 9 | +0.20 | 1 | 1.27 px |
| green | 36 | +0.62 | 17 | 1.23 px |
| yellow | 9 | +0.65 | 5 | 1.28 px |

The two that read wide (green, yellow) also have the softest outlines. That points at **where the outline's edge is
placed on a soft edge** (a fixed difference threshold sits further out on a softer, brighter-sided edge) rather than
at a fault in the fit. I have not proven it. It is a contrast effect of the outline, not a colour rule, so it is left
as it is. Options, none applied:

1. Place each outline point at the half-height of its own edge (subpixel, contrast-normalised) instead of at a fixed
   difference threshold. This is the general fix; it changes the silhouette for every part, so all bounds would need
   re-grading.
2. Widen the width bound with the measured edge width (an outline whose edge is 1.25 px wide is less certain than one
   at 1.0 px). This is honest, but it re-looks more rather than deciding more.
3. A per-measurement bias calibration (Part 2 of this work) corrects the mean over all scenes, but not a dependence on
   brightness.
4. Leave it: a straddle is a re-look, never a wrong decision. Every decision so far matched the spec.

### Measurement calibration (sim, v1)

**Superseded for the analyser** by `sim_v2` with the robust solid fit (see "Robust solid fit" below). This file
stays in the repository, unchanged, for its hash (pinned by a test). It is never applied to the v2 analyser: a file
fitted for another analyser method is not applied, and the record says why.

**What.** `config/perception/measurement_calibration_sim_v1.yaml` holds one additive bias for each of `height_mm`,
`width_mm` and `hole_diameter_mm`: height **−1.971 mm** (n 240, median −1.775, SD 1.170), width **+0.230 mm** (n 240,
median 0.138, SD 0.403), hole diameter **+0.478 mm** (n 120, median 0.600, SD 0.293). It is `provisional: true`,
`source: sim`. Fit rule (also in the file): bias = the MEAN error (measured − truth) over the upright and yaw (turned)
cases of the black, random2026 and random7 scenes, each measurement over the cases where it was measured (hole
diameter: holed parts read `present`). The family scene was NOT used (as in the grader's convention). The file lists
every case with its part bundle's SHA-256, the date (2026-11-28), the analyser version (`silhouette-solid-fit.v1` and
the git commit the fit ran at). **It must never be fitted on a held-out `split_v0` combination.** Reproduce it with
`scripts/fit_measurement_calibration.py --cases <dir> --out config/perception/measurement_calibration_sim_v1.yaml`;
the bundles hash the same on every build (the offline grader pins `entered_utc`; the viewer still stamps the time).

**Where it is applied.** `part_perception.analyse` subtracts the bias (corrected = measured − bias) before the
observation is built, so the sufficiency flags, configuration E and the part-scene adapter see corrected values;
only for captures whose source is `sim`, and only for an upright measured part (the population the bias was fitted
on). `details["solid"]` (height and footprint, which the part-scene adapter reads) is corrected with the same biases.
The bounds are unchanged (conservative: the fit removes a mean, not the spread). A robot capture is not corrected: no
robot calibration exists (`applied: false`, note "no robot measurement calibration: values uncorrected"). A missing or
invalid file on a sim capture corrects nothing and records the error; it is never skipped silently.

**Where it is recorded.** The disposition contract's `Observation` has no free field and the simulator vendors it, so
it is not changed. The record is `details["measurement_calibration"]` (`applied`, `file`, `version`, `sha256` of the
file, `source`, `corrections`, `uncorrected`, `note`), the part_scene.v1 annex's `measurement_calibration`, and a line in
the viewer's part analysis. `grade_part_perception.py --no-calibration` runs the same code with the correction off.

**Development numbers, no held-out case; fitted and evaluated on the same cases, so the "after" is optimistic.** The
family scene was not used for the fit (its "after" is the only one not fitted on). 72 upright looks per scene; error =
value − truth in mm, mean ± SD (n); bound median in mm (unchanged by the correction; the SD is unchanged too).

| Scene | Measurement | Before | After |
|---|---|---|---|
| black | height | −2.02 ± 0.98 (72); 4.3 | −0.05 ± 0.98 (72); 4.3 |
| black | width | +0.16 ± 0.39 (72); 2.3 | −0.07 ± 0.39 (72); 2.3 |
| black | hole diameter | +0.36 ± 0.42 (36); 2.4 | −0.12 ± 0.42 (36); 2.4 |
| family | height | −1.94 ± 1.18 (72); 4.4 | +0.03 ± 1.18 (72); 4.4 |
| family | width | +0.30 ± 0.39 (72); 2.3 | +0.07 ± 0.39 (72); 2.3 |
| family | hole diameter | +0.56 ± 0.16 (36); 2.4 | +0.08 ± 0.16 (36); 2.4 |
| random2026 | height | −1.90 ± 1.09 (72); 4.4 | +0.07 ± 1.09 (72); 4.4 |
| random2026 | width | +0.28 ± 0.39 (72); 2.3 | +0.05 ± 0.39 (72); 2.3 |
| random2026 | hole diameter | +0.54 ± 0.17 (36); 2.4 | +0.06 ± 0.17 (36); 2.4 |
| random7 | height | −1.93 ± 1.41 (72); 4.4 | +0.04 ± 1.41 (72); 4.4 |
| random7 | width | +0.26 ± 0.46 (72); 2.3 | +0.03 ± 0.46 (72); 2.3 |
| random7 | hole diameter | +0.54 ± 0.19 (36); 2.4 | +0.06 ± 0.19 (36); 2.4 |

Configuration E (spec_v2 + rules_v3, the defaults in `reasoner/policy.py`), decided of the 72 upright looks, and how
many of those decisions are the spec's `spec_disposition`:

| Scene | Before: decided | as the spec says | After: decided | as the spec says |
|---|---|---|---|---|
| black | 30 / 72 | 30 / 30 | 33 / 72 | 33 / 33 |
| family | 20 / 72 | 20 / 20 | 24 / 72 | 24 / 24 |
| random2026 | 17 / 72 | 17 / 17 | 27 / 72 | 27 / 27 |
| random7 | 17 / 72 | 17 / 17 | 23 / 72 | 23 / 23 |

No decision, before or after, differs from the spec. Three looks moved the other way, from a decision to
`remeasure` (the spec's disposition for that design is reject; not a wrong decision): family, random2026 and random7
`up_210_r2c3`. The eight yaw (turned) looks per scene stay at 0 decided (remeasure) before and after.

#### Leave-one-scene-out (owner, 2026-11-28)

The "after" above is in-sample: three of its four scenes were fitted on. **Leave-one-scene-out** fits the same rule
(the mean error over upright and yaw cases) on three scenes and scores the fourth, so no scene is scored with a bias
that saw it. Three of the four folds therefore include family in their fit, which the shipped file never does; the
family fold is exactly the shipped fit. The shipped file is unchanged (still fitted on black, random2026 and random7).

```sh
python scripts/grade_part_perception.py --cases <dir> --no-calibration --json uncorrected.json
python scripts/score_calibration_loso.py --rows uncorrected.json [--json loso.json]
```

The scorer reads the grader's uncorrected rows (one analysis per case) and applies each fold's bias exactly as
`analyse` does (corrected = round(measured − bias, 2), upright measured parts only); no flag or bound depends on the
correction, so no case is analysed again. It refuses rows graded with the calibration on. Its in-sample column
reproduces the counts above exactly.

Analyser `silhouette-solid-fit.v1` (half-level edges, main at 15a1e08), calibration `sim_v1`, offline renders at
reachy-1-2-sim `c46f4e4`. Configuration E (spec_v2 + rules_v3), decided of the 72 upright looks; every decision in
every column is the spec's `spec_disposition`:

| scene | leave-one-out fold: fitted on | its bias h / w / hole (mm) | uncorrected | in-sample (v1 file) | **leave-one-out** |
|---|---|---|---|---|---|
| black | family, random2026, random7 | −1.957 / +0.279 / +0.547 | 30 / 72 | 33 / 72 | **33 / 72** |
| family | black, random2026, random7 | −1.971 / +0.230 / +0.478 | 20 / 72 | 24 / 72 | **24 / 72** |
| random2026 | black, family, random7 | −1.983 / +0.236 / +0.482 | 17 / 72 | 27 / 72 | **28 / 72** |
| random7 | black, family, random2026 | −1.986 / +0.248 / +0.488 | 17 / 72 | 23 / 72 | **23 / 72** |
| all | | | 84 / 288 | 107 / 288 | **108 / 288** |

The four folds' biases are within 0.03 mm (height), 0.05 (width) and 0.07 (hole) of one another, so the correction
is a stable shift and not something fitted to the scene it is scored on: in-sample and leave-one-out differ by one
look (random2026, one more decided). Error per scene, upright looks, mm, mean (the SD is the same in every column, the
correction being a shift):

| scene | measurement | uncorrected (± SD, n) | in-sample | leave-one-out |
|---|---|---|---|---|
| black | height | −2.02 ± 0.98 (72) | −0.05 | −0.06 |
| black | width | +0.16 ± 0.39 (72) | −0.07 | −0.12 |
| black | hole diameter | +0.36 ± 0.42 (36) | −0.12 | −0.19 |
| family | height | −1.94 ± 1.18 (72) | +0.03 | +0.03 |
| family | width | +0.30 ± 0.39 (72) | +0.07 | +0.07 |
| family | hole diameter | +0.56 ± 0.16 (36) | +0.08 | +0.08 |
| random2026 | height | −1.90 ± 1.09 (72) | +0.07 | +0.08 |
| random2026 | width | +0.28 ± 0.39 (72) | +0.05 | +0.04 |
| random2026 | hole diameter | +0.54 ± 0.17 (36) | +0.06 | +0.06 |
| random7 | height | −1.93 ± 1.41 (72) | +0.04 | +0.06 |
| random7 | width | +0.26 ± 0.46 (72) | +0.03 | +0.01 |
| random7 | hole diameter | +0.54 ± 0.19 (36) | +0.06 | +0.05 |

Still development numbers: the analyser's thresholds and bound floors were set on these same scenes, so
leave-one-scene-out tests the calibration, not the analyser. No `split_v0` held-out combination was rendered.

**Left out on purpose: the shadow-mask edge fix.** The shadow mask also zeroes the outer tail of a part's own edge
(it looks like the board evenly dimmed), which makes a cliff about 0.5 to 1 px outside the edge. Taking the
half-level crossing on the difference before that zeroing was tried with these half-level edges. Under ±1 grey-level
noise on every frame (20 seeds) it made black_221 less repeatable (height SD 1.15 → 1.48 mm, width SD 0.26 → 0.33)
and moved black_120_turned's height by −2.85 mm, outside its golden's 1 mm. So it is not applied.

## Robust solid fit (`silhouette-solid-fit.v2`, 2026-11-28)

Owner decision on #109, option (a): make the fit robust to the width-height trade-off; never loosen the golden
tolerance. The outline (half-level edges) is unchanged. The numbers above this section are the v1 analyser's.

### The cause: a fit that stopped short

From above, a wider, shorter solid explains nearly the same outline. On black_221 the v1 fit read 65.42 mm, but the
cost along the height, with the other parameters re-solved, has its minimum near 67.7 mm, and the profile was jagged:
the footprint stayed frozen for several steps while the height moved. The silhouette's hull was built from the
projected points **rounded to float32**, so the outline distances moved in steps of about 2 × 10⁻⁵ px. That is as large
as the fit's finite-difference steps, so its Jacobian was noise and the solver stopped wherever that noise stalled it.
±1 grey level of image noise then moved the stopping point by SD 1.2 to 1.5 mm, with jumps of 5 mm. That is the
cross-platform golden failure of #109.

### What changed (`part_geometry.fit_solid`)

- **Full-precision silhouettes.** The hull's vertices are the float64 projections; only the choice of vertices
  uses float32 (OpenCV needs it).
- **One solid from both eyes.** This was already so in v1, and is now stated and tested. Both eyes and both captures
  share one parameter set. Each eye sees the solid through its own board pose, and the solid stands on the board
  with its top face parallel to the board plane at its height. Nothing per eye is free.
- **Multi-start, then a scan along the height.** For the box and the upright cylinder, after the multi-start the
  height is stepped ±16 mm in 2 mm steps. At each step the other parameters are re-solved, each warm-started from its
  neighbour so the scan follows the trade-off's valley. The lowest point is refined, and kept only if it is lower.
  The fit cannot settle in a side minimum.
- **No prior.** Nothing pulls toward the spec's nominal sizes. A test fits synthetic outlines of off-spec solids
  (41.3 × 57.9 mm and 35.5 × 33.1 mm cylinders, a 33.3 × 44.4 mm block) and recovers each to within 0.3 mm.
- **The correlation in the bounds.** The width's fit term is now 2σ of the width itself, from the joint covariance
  (for a square block, (a + b) / 2 including cov(a, b)); before, it was the largest single footprint σ. The
  `Observation` has one bound per size and no joint field, so the tie travels in `details["bounds"]["height_width"]`
  and in the part-scene annex's `height_width`:
  - `correlation`;
  - `width_per_height_mm`, how far the width moves per mm of height along the trade-off;
  - `width_2sigma_given_height_mm`, the width's fit term if the height were known.

  On black_221: −0.83, −0.227, 0.03 mm.

### The gate: ±1 grey level of noise

`scripts/check_fit_noise.py`: every pixel of every part frame moved by −1, 0 or +1 grey level (numpy seeds 1 to 20),
clean reference, calibration off. Gate: height SD ≤ 0.5 mm and width SD ≤ 0.3 mm.

| fixture | v1 height SD (range) | v1 width SD | **v2 height SD (range)** | **v2 width SD** |
|---|---|---|---|---|
| black_221 | 1.15 mm (64.68 to 70.55) | 0.26 | **0.010 (67.65 to 67.68)** | **0.004** |
| black_120_turned | 1.54 (64.33 to 69.99) | 0.35 | **0.011 (68.19 to 68.22)** | **0.004** |
| black_220_tilted | `unknown`, no size | | `unknown`, no size | |

The part-scene goldens were regenerated for v2 and pass at the unchanged tolerance (1 mm in the scene, 1 in the
annex).

### Re-grade (offline renders at reachy-1-2-sim `c46f4e4`)

Error, uncorrected, upright looks (72 per scene), mm, mean ± SD; correlation of the height and width errors:

| scene | height v1 → v2 | width v1 → v2 | hole diameter v1 → v2 | error correlation v1 → v2 |
|---|---|---|---|---|
| black | −2.02 ± 0.98 → −1.91 ± **0.44** | +0.16 ± 0.39 → +0.14 ± **0.27** | +0.36 ± 0.42 → +0.34 ± 0.52 | −0.58 → −0.53 |
| family | −1.94 ± 1.18 → −1.91 ± **0.63** | +0.30 ± 0.39 → +0.27 ± **0.32** | +0.56 ± 0.16 → +0.52 ± 0.18 | −0.80 → −0.65 |
| random2026 | −1.90 ± 1.09 → −1.88 ± **0.57** | +0.28 ± 0.39 → +0.26 ± **0.31** | +0.54 ± 0.17 → +0.52 ± 0.16 | −0.72 → −0.46 |
| random7 | −1.93 ± 1.41 → −1.98 ± **0.70** | +0.26 ± 0.46 → +0.25 ± **0.31** | +0.54 ± 0.19 → +0.56 ± 0.13 | −0.84 → −0.51 |

- The height spread halves in every scene, and the largest height error drops from 4.6 to 6.2 mm to 2.9 to 4.0.
- The height bound now holds the truth in **72 / 72** looks in every scene; on v1 it was 68 to 69. The bound
  medians are 4.5 to 4.6 mm (v1: 4.3 to 4.4), because the fit's 2σ term is now a real one. The width bound holds
  72 / 72, as before.
- The mean height bias is unchanged (about −1.9 mm). It is not from the fit.
- The hole diameter's spread on black is a little wider (0.42 → 0.52). The hole is read on the fitted top face,
  which moved.
- Turned blocks (yaw): height error mean −2.0 to −2.4 → −1.4 to −1.7 mm.
- Lying parts (36): `lying` 29 (was 24), `unknown` 7, never `upright`. Kind is wrong in 3 (was 2): two on black,
  one on family.
- Tilted parts (24, rendered at a720f6b): `unknown` 24 / 24. The best cost is now 0.39 against the limit 0.16
  (was 0.43).
- Under spec_v1 (± 5 mm height tolerance) E now decides 0 of 72 per scene (was 1 to 2): the slightly wider height
  bound straddles it. spec_v2 is the default.

**Calibration `sim_v2`** (`config/perception/measurement_calibration_sim_v2.yaml`): the same rule and cases as v1,
fitted at 1cce26a with a clean tree. Height **−1.882 mm** (n 240, median −1.82, SD 0.568); width **+0.202** (n 240,
median 0.11, SD 0.290); hole diameter **+0.473** (n 120, median 0.60, SD 0.331). Its `analyser.method` is
`silhouette-solid-fit.v2`. `sim_v1` is kept, and its SHA-256 is pinned by a test.

Configuration E (spec_v2 + rules_v3), decided of 72 upright looks. Every decision in every column is the spec's:

| scene | leave-one-out fold: bias h / w / hole (mm) | uncorrected | in-sample (v2 file) | **leave-one-out** | v1 analyser + sim_v1: uncorrected / in-sample / leave-one-out |
|---|---|---|---|---|---|
| black | −1.877 / +0.246 / +0.539 | 30 | 35 | **35** | 30 / 33 / 33 |
| family | −1.882 / +0.202 / +0.473 | 23 | 27 | **27** | 20 / 24 / 24 |
| random2026 | −1.892 / +0.207 / +0.472 | 24 | 32 | **32** | 17 / 27 / 28 |
| random7 | −1.866 / +0.213 / +0.462 | 22 | 31 | **31** | 17 / 23 / 23 |
| all | | 99 / 288 | 125 / 288 | **125 / 288** | 84 / 107 / 108 |

The folds' biases agree to 0.03 mm (height), 0.05 (width) and 0.08 (hole), and in-sample equals leave-one-out in
every scene. After correction, the per-scene mean errors are within 0.11 mm (height), 0.11 (width) and 0.20 (hole)
of zero, leave-one-out.

**The green and yellow width effect is not closed by the fit.** Upright cylinders, all scenes, width error (mm), and
how many read over 0.7 mm wide:

| colour | n | outline edge width | v1: width error, over 0.7 | **v2: width error, over 0.7** |
|---|---|---|---|---|
| black | 36 | 1.04 px | +0.26, 5 | **+0.21, 2** |
| blue | 54 | 1.05 | +0.30, 12 | **+0.30, 8** |
| orange | 9 | 1.27 | +0.20, 1 | **+0.03, 0** |
| green | 36 | 1.23 | +0.62, 17 | **+0.54, 8** |
| yellow | 9 | 1.28 | +0.65, 4 | **+0.69, 2** |

Fewer cylinders read over 0.7 mm wide, because the spread is smaller. But green and yellow together still read
0.36 mm wider than black (v1: 0.37). So the fit's trade-off was **not** the cause of the colour gap: the fit now
holds still under noise and the gap stays. What is left points at the outline's edge placement on a soft edge
(options 1 and 2 under "What is left: width on bright cylinders"). Orange, also soft-edged (1.27 px), does not read
wide, so it is not the edge width alone. Not investigated further here. (The v1 "over 0.7" counts are recomputed
from the same rows as v2, so yellow reads 4 here and 5 in the older table.)

**The three PART210 r2c3 looks** (family, random2026, random7), which v1's correction moved from `reject` to
`remeasure`, now read 23.37 mm high uncorrected and 25.25 corrected (true 25.40; bound ± 4.42), and 49.31 / 49.11 mm
wide (true 49.21). E gives `reject` by R4, the spec's disposition, both uncorrected and corrected. The black look at
r2c3, which v1 read 20.40 mm high (remeasure by R7, uncorrected), now reads 24.18 and gives `reject` too.

## Into a perceived scene (#101)

`perception/part_scene_adapter.py` turns one analysed part run, the session's empty-board reference and the
session's head-sweep board pose into a `perceived_scene.v1` document. `SceneMemoryStore` (#85) and the reasoner's
scene paths (#80) take that document. Sim only.

- **The scene** (validated by `scene_contract`) has one `PerceivedObject` per presented part:
  - kind: block becomes `cube`;
  - centre and top-face point, through the board pose into the torso frame;
  - measured `size_m`, with `size_source: measured`;
  - the square it stands on;
  - **provisional** bounds (§1.6: no bounds row exists for this pipeline, so they can refuse but never permit);
  - provenance: the part bundle's SHA-256, the image hashes of the first capture at the measured zoom, and the neck
    read-back;
  - the `RigIdentity`: the head sweep's physical rig, at the part's zoom, calibration and epoch.

  The other squares are `empty` only when nothing else changed against the empty board. A part with an `unknown`
  kind makes no object, and then every square is `unknown`.
- **The annex** (`part_scene.v1`, keyed by `scene_id` and object index) carries what the scene contract has no
  field for: the whole #81 observation (height and width with bounds, hole, orientation, flags, colour), the board
  position and both bundles' hashes. The wire contract is unchanged; the simulator vendors it.
- **Refused:** a head sweep of another rig epoch (the rig moved in between), another source, no board pose, an
  analysis of another bundle, a robot capture, or no capture time.
- `kind_confidence` is 1 − (the chosen solid's fit cost ÷ the best fit of the other kind), not a detector score.
  `stereo_*` are 0: there is no stereo matching.

### Command line

```bash
python scripts/part_scene.py part.zip --reference empty-board.zip --head-sweep head-sweep.zip \
    --captured-utc 2026-11-28T12:00:00Z --out out/part1
```

Writes `out/part1.perceived_scene.json` (validated by `scene_contract`) and `out/part1.part_scene.json` (the annex).
A bundle does not record the measured scene, the mount or the rig epoch, so they are options: `--rig-layout-id`
(default `FWDCenterLabSivaPool`), `--mount-id` (default `october-2026`), `--rig-epoch` (default 0: the epoch the head
sweep and the part were captured under) and `--scene-name`. `--captured-utc` is used only when the bundle records no
receive time. `--out-dir` puts the files elsewhere. Exit status 2, with the reason on stderr, when the inputs are
refused (`PartSceneRefused`, `PartRefused`, `SceneRefused`); nothing is written then. Offline: nothing is moved or sent.

### In the viewer: Add to scene memory

Sim only (`--source sim`); a robot viewer refuses. The page's *Scene memory* box, and these routes:

1. Run the **Head sweep** procedure and press *Keep this run as the head sweep* **before starting another run** (a new
   run replaces the current one), or `PUT /api/stereo/part/head-sweep` with a head-sweep bundle `.zip` as the body.
   The board pose is fitted at once. Keeping a sweep also records the scene memory's rig epoch at that time, and
   the **sim scene** the rig is in (`perception/sim_scene_identity.py`, #85/#13): the scene the operator selected
   (`--sim-scene`; StereoLauncher.sh passes it, default `FWDCenterLabSivaPool`), checked against the sim camera
   service's read-only `GET /scene` when the viewer has its URL (`--sim-panel-url`; the launcher passes it). If they
   disagree, or the viewer knows no scene, the sweep is refused (409). The simulator has **no read-only scene or
   compiled-model hash** yet (asked for in reachy-1-2-sim#232), so `RigIdentity.scene_sha256` stays empty and the
   scene is known by its name: scene memory then requires the names to match, so an entry remembered in
   `FWDCenterLabSivaPool` is inactive ("rig mismatch (scene_name)") while the rig is `FWDCenterLabSivaPoolBlack`.
   Where both rigs carry a hash, the hash decides, as before. A scene file edited in place keeps its name and is not
   told apart until the hash exists.
2. Keep the empty-board reference and analyse the part as before.
3. Tick *Confirm* and press *Add to scene memory* (`POST /api/stereo/part/scene` with `{"confirm": true}`; without it,
   409). It builds the part scene from exactly the analysed run, the kept reference and the kept sweep, and adds it to
   the `SceneMemoryStore` (one sighting; the part's rig epoch is the store's). Refused with 409 and the reason: no
   analysis, no reference, no head sweep, a sweep from before the rig epoch changed, a part scene refusal, or a
   store error. A new analysis drops the scene (it is of the older look).

The store is `--scene-memory PATH` (default `SCENE_MEMORY_PATH`, else `outputs/scene_memory/scene_memory.sqlite`,
beside the decision store's `outputs/decisions/`, and never committed). It is the one thing the part routes write, and
only on the confirm.

### In the decision

When the decision panel decides in `mode: "part"` and a scene was added for exactly that analysed bundle, the request's
observation is the annex's (identical to the analysis's), the decision carries a `PART_SCENE` reason naming the
`scene_id`, and `perceived_scene.json` and `part_scene.json` are kept in `<decision store stem>_evidence/decision-<id>/`
beside the decision store. The disposition contract and the decision store's schema are unchanged. With no scene
built, the decision is exactly as before.

## Limits that hold today

- **Robot:** there is no lens calibration at zoom OUT or IN (#4), so nothing metric is reported from a robot
  capture (`depth_insufficient`, with the reason). The captures can still be collected.
- **The empty-board run must match:** same head pose (within 1°), same zoom, same lighting, board not moved.
- **Black on black:** a black part over black tape shows no edge there. Those outline points count only as a lower
  limit. On the marked spot r2c2 the PART parts do not reach the tape.
- **Real black PLA** under lab light, a pale part on the white board, and real shadows are untested. The sim has no
  auto-exposure and no noise.
- **Known limitation: bright cylinders read wide (the colour width gap).** On the sim, upright green and yellow
  cylinders read **0.36 mm wider** than black ones (v2 analyser; v1: 0.37). It is not the fit (see "Robust solid
  fit": the fit holds still under noise and the gap stays). It most likely comes from where the outline's edge is put
  on a softer, brighter-sided edge, but that is not proven. The sim calibration's width bias (+0.202 mm, one value
  for every colour) absorbs the mean of it, not the colour dependence. A straddle is a re-look, never a wrong
  decision, and no decision on the development set differs from the spec. **Revisit with robot images:** the real
  lens, real PLA and lab light will change the edges, so a fix tuned to the sim's renders would not carry over. Left
  as it is until then (owner, 2026-11-28).
