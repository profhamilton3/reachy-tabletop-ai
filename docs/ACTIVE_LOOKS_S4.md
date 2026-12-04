# S4: `run_dev_trials.py --relooks active` (#131, sim #271)

Serves each re-look through `looks_v0` (`choose_look`) and renders it through S3's look plan. Offline: no robot, no
live sim, no AI call. Only E (and A, which never re-looks) decides; the AI configurations and B are not part of S4.

```bash
python scripts/run_dev_trials.py --cases <first looks> --relooks active --passive-relooks <passive root> \
    --look-renders <dir> --sim-repo <sim checkout> [--sim-python python3] [--arm-parked] [--sample N --seed S]
```

- A look the table names (fresh, close, reframe) becomes a plan entry (neck pose from the sim's `--print-poses` table,
  zooms OUT and IN) and is rendered by `sim_render_part_cases.py --look-plan`, with its own empty-board reference.
- A `none` row takes the passive ladder's look anyway (D3), from `--passive-relooks`.
- The run re-runs E-passive beside E-active (same code, same cases) and computes E-active-skip from the active run.
- `--arm-parked` is D5: first looks, passive renders and active looks must all be rendered with the parked arm; a render
  made with the other condition stops the run.
- Per look, `looks.json` records the look taken (`served`: action, row, variant, rule, plan look id, the render's
  provenance, looks table hash), its neck goal and its modelled time. `summary.json` `active` has the new figures.

K4b (owner E1, 2026-12-03): `board_arm` in the analyser's details says whether the board is lost in an eye while the
projected arm covers its region there (the other eye's pose carried over the stereo rig; sim captures only; `unknown`
without joint angles or on a robot capture). Row K4b: reframe, before K5. Otherwise a lost board keeps K7.

Modelled time per look: the head gate's minimum and speed are real; the zoom, focus-lock and capture durations
(`active_looks.ZOOM_COMMAND_S`, `FOCUS_LOCK_S`, `CAPTURE_S`) are assumptions until measured on the option B subset.

## Smoke check (not results)

20 development cases (`--sample 20 --seed 2026`) of 110 black-scene first looks, E only, no AI calls, sim `d9bafb0`.

| figure | arm at rest | D5 parked |
|---|---|---|
| looks taken | K6 none 7, K5 none 7, K14 none 5, K1 fresh 3, K3 close 3 | K6 none 8, K5 none 6, K14 none 5, K1 fresh 3, K3 close 3 |
| referrals converted / wrong decisions added | 0 / 0 | 0 / 0 |
| looks per case, active (passive) | 2.25 (2.2) | 2.25 (2.2) |
| futile looks (none rows; robot_body false positives) | 19 (19; 0) | 19 (19; 0) |
| coverage: passive / active / skip | 0.25 / 0.25 / 0.20 | 0.25 / 0.25 / 0.20 |
| K4b / robot_body looks | 0 / 0 | 0 / 0 |
| modelled s per case, active / passive | 13.3 / 11.4 | 13.3 / 11.4 |

It shows the plumbing runs end to end in both arm conditions. K4b and robot_body never fired on these 20 cases, so
neither path is exercised by real renders here.
