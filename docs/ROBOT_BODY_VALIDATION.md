# robot_body cause: validation on sim renders (S1b, #137; sim #271)

`perception/robot_body.py` projects the right arm's links into each eye from the joint angles recorded with the
capture (pair `arm_context.joints_deg`) and compares them with the part's silhouette. The cause is added to
`occluded` (any raised cause) and to `feature_not_visible` (only when `top_face_out_of_picture` was raised). No joint
angles, or any outside its travel: state `unknown`, no cause.

Truth: the sim's robot-geometry segmentation (`sim_render_part_cases.py --robot-segmentation`: 1 part, 2 right arm,
3 the rest of the robot), at the zoom the analyser measured at. Truth state `robot_body` = arm pixels inside the part
mask grown by 12 px reach 25 px in either eye. Script: `scripts/validate_robot_body.py`. Black scene, development
cases only (upright set and the look plans below), sim `d9bafb0`.

| set | cases | measured | agree | false positives | false negatives | truth `robot_body` |
|---|---|---|---|---|---|---|
| arm at rest, upright 72 | 72 | 72 | 72 | 0 | 0 | 0 |
| D5 parked, upright 72 | 72 | 72 | 60 | 12 | 0 | 0 |
| D5 parked, 24 close/reframe looks | 24 | 18 | 15 | 3 | 0 | 0 |
| D5 parked, 30 looks turned toward the arm (test only) | 30 | 8 | 8 | 0 | 0 | 0 |
| any set with the joint angles stripped | 72 | 0 | all `unknown` | | | |

Projected arm area over labelled arm area: median 1.16 at rest, 1.84 parked (p10 1.14, p90 2.55).

**What this does and does not show.**
- **No true positive was reachable.** In every measured case the arm stayed at least 12 px from the part, so the
  recall of the cause on real overlaps is untested on renders (unit tests cover it with synthetic cameras). When the
  arm did approach the part (the turned-toward looks, and the TRANSPORT pose), the analyser's grid finder lost the
  board and measured nothing (22 of 30 looks unmeasured), so the cause has nothing to attach to. That is a finding
  about D5: the pose must block only part of the board.
- **False positives are near misses.** All 15 are parts in column 3 (rows 2 and 3) within a few pixels of the arm at
  zoom IN. The capsules are 1.8 times the labelled arm's area; radii were fitted to the labels (recall of labelled
  pixels about 70 %) and are a trade-off between false positives and misses.
- Not modelled: head, chest, left arm.
- The live viewer does not record arm joints yet, so on the robot every bundle is `unknown` until it does.

## D5 parked pose

`look_plan.PARKED_ARM` (`d5_parked_v0`): 30 % of the way from taught PICK_SAFE to taught TRANSPORT. Read back on the
sim (goal in brackets): shoulder pitch 11.20 (11.01), roll 0.20 (0.18), arm yaw -3.87 (-3.88), elbow -102.45
(-103.02), forearm yaw -2.03 (-2.03), wrist pitch -4.47 (-4.63), wrist roll 30.46 (30.46), gripper 20.06 (not
commanded); within 1.5 deg, asserted. Candidates tried on one development case
(`up_110_r2c2`) before fixing it: TRANSPORT, B2_PLACE and a 50 % blend hid so much of the board that nothing could be
measured; PICK_SAFE and PICK blocked almost none. No set was rendered before the pose was fixed.
Stereo pair at board_view, zoom OUT: `docs/images/d5_parked_arm_board_view_out_pair.png`.
Note: the neck settles at pitch 64.78 for a 64.0 goal in the sim (pre-existing; the plan check is on the goal).
