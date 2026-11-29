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
   with cast shadows removed. No detector, so no PART classes are needed. Each outline point is then placed, along
   the outline's normal, at the **maximum of the brightness gradient** across the edge (sub-pixel; the gradient of
   that difference, taken before shadow pixels are zeroed). No fixed level: see "Edge placement (v2)" below.
3. **Size and shape:** a box, an upright cylinder and a lying cylinder, each standing on the board, are fitted to
   the outlines of both eyes and both captures at zoom IN. The best must explain the outline, and the other shape
   must fit clearly worse; otherwise kind and orientation are `unknown`. Zoom OUT is only a cross-check.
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

The height bias is similar on all three rows (−1.9, −2.3, −1.6 mm). These numbers are the UNCORRECTED ones of the v1
analyser (half-level edges); for v2 see "Edge placement (v2)", and for the simulator-only correction "Measurement
calibration". It says nothing about the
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

**Owner decision (2026-11-28): the general fix, as the maximum of the brightness gradient.** That is not quite option
1 (half-height of the edge), so it was implemented as a new option; see the next section.

### Edge placement (v2): the gradient maximum (2026-11-28)

**What changed** (`part_geometry._refine` and `_edge_peak`, `EDGE_METHOD = "gradient-max.v1"`, analyser method
`silhouette-solid-fit.v2`). Each outline point used to go where the difference fell to half of its median 2 to 4 px
inside. Now it goes to the steepest fall of the difference along the normal: the change over one pixel, sampled
every 0.25 px over ±5.5 px, its peak refined by a parabola through the samples one pixel either side. That needs no
level, so a dim, bright, sharp or soft edge is placed at the same point, its inflection. No per-colour threshold, and
nothing was fitted to the palette. The edge's width (the `blurred` flag) is measured as before.

**A second cause, found on the way.** The shadow mask also zeroes the outer tail of a part's own edge (it looks like
the board evenly dimmed), so the difference fell off a cliff about 0.5 to 1 px outside the edge. A gradient taken on
that finds the cliff, so it is taken on the difference before the zeroing. The shadow mask still decides what the
blob is.

**Synthetic check** (`tests/test_part_edge.py`, a disc of radius 30 px, anti-aliased, blurred): the old placement read
a pale disc +0.29 px wide at σ 1.4 and +0.80 at σ 2.0. The new one reads every disc, dark or pale, σ 0.6 to 2.0,
within 0.07 px. (A blurred convex edge's inflection moves in by about σ²/2R.)

**Sim, uncorrected, 72 upright looks per scene** (the cases rendered at reachy-1-2-sim `c46f4e4`; error = value −
truth, mm, mean ± SD (n)):

| scene | height, v1 → v2 | width, v1 → v2 | hole diameter, v1 → v2 | height inside its bound |
|---|---|---|---|---|
| black | −2.02 ± 0.98 → −1.69 ± 0.82 | +0.16 ± 0.39 → +0.19 ± 0.43 | +0.36 ± 0.42 → +0.33 ± 0.46 (36) | 69 → 72 / 72 |
| family | −1.94 ± 1.18 → −1.92 ± 1.13 (71) | +0.30 ± 0.39 → +0.29 ± 0.41 (71) | +0.56 ± 0.16 → +0.51 ± 0.21 (35) | 68 / 72 → 68 / 71 |
| random2026 | −1.90 ± 1.09 → −1.96 ± 1.03 (71) | +0.28 ± 0.39 → +0.29 ± 0.37 (71) | +0.54 ± 0.17 → +0.53 ± 0.20 (35) | 69 / 72 → 70 / 71 |
| random7 | −1.93 ± 1.41 → −2.06 ± 1.32 | +0.26 ± 0.46 → +0.34 ± 0.45 | +0.54 ± 0.19 → +0.56 ± 0.23 (36) | 68 → 68 / 72 |

Width of upright cylinders by the part's colour (all scenes), v1 → v2:

| colour | n | width error | over 0.7 mm | outline edge width |
|---|---|---|---|---|
| black | 36 | +0.26 → +0.32 | 5 → 6 | 1.04 px |
| blue | 54 | +0.30 → +0.45 | 12 → 17 | 1.05 px |
| orange | 9 | +0.20 → −0.03 | 1 → 0 | 1.27 px |
| green | 36 → 34 | +0.62 → +0.60 | 17 → 17 | 1.23 px |
| yellow | 9 | +0.65 → +0.75 | 4 → 4 | 1.28 px |

What this says:

- **The height spread is smaller in every scene** (SD 0.98 → 0.82 on black), and black heights now all lie inside
  their bounds. Width and hole diameter barely move.
- **The dependence of width on edge softness is halved** (upright cylinders: +1.30 → +0.62 mm per px of edge width,
  r 0.29 → 0.16), **but the colour gap is not closed**: green and yellow still read about 0.6 to 0.75 mm wide. So edge
  placement was not the main cause.
- **What drives it instead: width and height trade off in the fit.** Seen from nearly above, a slightly wider and
  shorter solid explains the same top face. On the v1 run the two errors are anti-correlated, −0.90 to −0.97 on the
  cylinders, about −3.5 mm of height per +1 mm of width, and the looks over +0.7 mm wide read 3 to 5 mm short. The
  holed cylinders do it most (PART211 15 / 36, PART221 18 / 36 over +0.7 mm, against 2 to 4 for PART210 and PART220).
  That is a property of the view and the solid fit, not of the colour. Not changed here.
- **New misses:** PART221 on r1c2 (family and random2026: the same frames) is now `unknown`: its best fit cost is
  0.160 against the limit 0.16, so it is `occluded` and E re-looks (R10). PART121 on r3c2 (black) reads −2.43 mm
  narrow against a width bound of 2.31: the outline points moved by under 0.25 px, but 31 % of that outline lies
  against black tape (a lower limit only), and the box fit flips. Its spec disposition is `remeasure`, so no
  decision depended on it. It is the only width outside its bound (v1: none).
- Unchanged: kind and orientation on the other upright looks, hole presence, colour, `occluded` 24 / 24, `blurred`
  48 / 48. Lying: `lying` 24 → 26, `unknown` 12 → 10, never `upright`; kind wrong 2 → 3 (PART210 end-on in family, as
  well as PART211). Tilted cases were not re-rendered for this run.

### Measurement calibration (sim, v2; v1 kept)

**What.** `config/perception/measurement_calibration_sim_v2.yaml` holds one additive bias for each of `height_mm`,
`width_mm` and `hole_diameter_mm`, fitted on the v2 analyser (gradient-max edges): height **−1.876 mm** (n 239,
median −1.651, SD 1.116), width **+0.262 mm** (n 239, median 0.170, SD 0.412), hole diameter **+0.471 mm** (n 119,
median 0.600, SD 0.334). It is `provisional: true`, `source: sim`. Fit rule (also in the file): bias = the MEAN error
(measured − truth) over the upright and yaw (turned) cases of the black, random2026 and random7 scenes, each
measurement over the cases where it was measured (hole diameter: holed parts read `present`). The family scene was NOT
used (as in the grader's convention). The file lists every case with its part bundle's SHA-256, the date
(2026-11-28), the analyser method (`silhouette-solid-fit.v2`) and the git commit the fit ran at (`a6edcda`, clean
tree). **It must never be fitted on a held-out `split_v0` combination.** Reproduce it with
`scripts/fit_measurement_calibration.py --cases <dir> --out config/perception/measurement_calibration_sim_v2.yaml`;
the bundles hash the same on every build (the offline grader pins `entered_utc`; the viewer still stamps the time).

**v1 is kept, never applied.** `measurement_calibration_sim_v1.yaml` (height −1.971, width +0.230, hole +0.478; SHA-256
`313574746da4…8c91`, pinned by a test) is the file the v1 analyser's corrected numbers were made with. A file whose
`analyser.method` is not the analyser's own is **not applied**, and the record says why (`applied: false`, "fitted
for another analyser method", the error naming both methods): a bias belongs to the method that made the errors.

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

#### Honest numbers: leave one scene out

**In-sample** is the shipped file applied to every scene; it was fitted on black, random2026 and random7, so those
three are scored on the cases they were fitted on (optimistic), and family is the only scene it never saw.
**Leave-one-scene-out** fits the same rule on three scenes and scores the fourth (owner, 2026-11-28); three of the
four folds therefore include family in their fit, which the shipped file never does. The family fold IS the shipped
fit. The shipped file stays fitted on all development cases. Reproduce with

```sh
python scripts/grade_part_perception.py --cases <dir> --no-calibration --json uncorrected.json
python scripts/score_calibration_loso.py --rows uncorrected.json
```

(the scorer applies each fold's bias to the uncorrected observations exactly as `analyse` does; on the v1 analyser it
reproduces the v1 in-sample decision counts 33 / 24 / 27 / 23 exactly).

Configuration E (spec_v2 + rules_v3, the defaults in `reasoner/policy.py`), decided of the 72 upright looks; every
decision in every column is the spec's `spec_disposition` (no wrong accept, reject or rework):

| scene | leave-one-out bias h / w / hole (mm) | uncorrected | in-sample | **leave-one-out** | v1 analyser: in-sample, leave-one-out |
|---|---|---|---|---|---|
| black | −1.941 / +0.289 / +0.531 | 24 / 72 | 34 / 72 | **34 / 72** | 33, 33 |
| family | −1.876 / +0.262 / +0.471 | 16 / 72 | 25 / 72 | **25 / 72** | 24, 24 |
| random2026 | −1.868 / +0.262 / +0.465 | 16 / 72 | 30 / 72 | **30 / 72** | 27, 28 |
| random7 | −1.837 / +0.247 / +0.452 | 20 / 72 | 29 / 72 | **28 / 72** | 23, 23 |
| all | | 76 / 288 | 118 / 288 | **117 / 288** | 107, 108 |

The four fold biases are within about 0.10 mm (height), 0.04 (width) and 0.08 (hole) of one another, so the
in-sample and leave-one-out decision rates agree to within one look per scene: the correction is a stable shift,
not something fitted to the scene it is scored on. The v1 analyser (half-level edges, v1 file) decided 30 / 20 / 17 /
17 uncorrected, more than v2's 24 / 16 / 16 / 20, but fewer once corrected: v2's smaller height spread is what the
correction can use. Against v1 + its file, 18 looks gained a decision and 7 lost one: R7 straddles on family PART211 r1c3 and
r3c1, PART220 r2c1 and PART221 r2c3 and on random2026 PART221 r2c3, and PART221 r1c2 in family and random2026, now
`unknown` (R10).

**The three PART210 r2c3 looks** (family, random2026, random7), which v1's correction moved from reject to
`remeasure`: all three now read 25.58 mm high against 25.4 (bound ± 4.07) and 49.07 mm wide against 49.2, and E gives
`reject` by R4, the spec's disposition, both uncorrected and corrected (black too). Under v1 they read 25.43
uncorrected, and v1's +1.97 mm moved them to 27.40, onto the straddle.

Error per scene and measurement, upright looks, mm, mean ± SD (n) (the SD is the same in every column: the
correction is a shift):

| scene | measurement | uncorrected | in-sample | leave-one-out |
|---|---|---|---|---|
| black | height | −1.69 ± 0.82 (72) | +0.19 | +0.25 |
| black | width | +0.19 ± 0.43 (72) | −0.07 | −0.10 |
| black | hole diameter | +0.33 ± 0.46 (36) | −0.14 | −0.20 |
| family | height | −1.92 ± 1.13 (71) | −0.04 | −0.04 |
| family | width | +0.29 ± 0.41 (71) | +0.03 | +0.03 |
| family | hole diameter | +0.51 ± 0.21 (35) | +0.04 | +0.04 |
| random2026 | height | −1.96 ± 1.03 (71) | −0.08 | −0.09 |
| random2026 | width | +0.29 ± 0.37 (71) | +0.03 | +0.03 |
| random2026 | hole diameter | +0.53 ± 0.20 (35) | +0.06 | +0.07 |
| random7 | height | −2.06 ± 1.32 (72) | −0.18 | −0.22 |
| random7 | width | +0.34 ± 0.45 (72) | +0.08 | +0.09 |
| random7 | hole diameter | +0.56 ± 0.23 (36) | +0.09 | +0.11 |

The eight yaw (turned) looks per scene stay at 0 decided (their spec disposition is `remeasure`).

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
   The board pose is fitted at once. Keeping a sweep also records the scene memory's rig epoch at that time.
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
