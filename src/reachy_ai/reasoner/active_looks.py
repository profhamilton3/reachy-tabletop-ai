"""Active looks in the development trials (S4, #131, sim #271): the neck pose of a look `looks_v0` chose, the plan
entry the render script takes, and the modelled time of a look from the robot's head gate.

Pure and offline: no sim, no SDK and no motion. A look here is data for `reasoner/look_plan.py` (explicit neck pose and
zooms, checked there against the #273 margin); nothing in this module commands a robot.
"""
from __future__ import annotations

from reachy_ai import config
from reachy_ai.reasoner import look_plan as lp

ZOOMS = ("OUT", "IN")
BOARD_VIEW_NECK = dict(zip(lp.NECK_JOINTS, (float(v) for v in config.HEAD_PRESETS["board_view"])))

#: Times that no document measures yet. They are ASSUMPTIONS for the modelled time per look, replaced by the measured
#: ones on the option B subset (live sim); the head gate's own numbers (config.HEAD_*) are the real limits.
ZOOM_COMMAND_S = 2.0     # one zoom command, until the lens has settled
FOCUS_LOCK_S = 2.0       # the focus lock of a zoom IN step
CAPTURE_S = 0.5          # one capture's frames, after the settle delay (config.CAPTURE_SETTLE_S)
ASSUMED = ("zoom command, focus lock and capture durations are assumptions (ZOOM_COMMAND_S, FOCUS_LOCK_S, CAPTURE_S) "
           "until they are measured on the option B subset; the head move is the gate's own minimum and speed")


def neck_for(action: str, cell: str, poses: dict) -> dict:
    """The neck goal of an active look: `fresh` is the first look's own pose (board_view); `close` and `reframe` are
    the cell's proposed poses (`sim_render_part_cases.py --print-poses`). ValueError for none, an unknown action or
    a cell with no pose."""
    if action == "fresh":
        return dict(BOARD_VIEW_NECK)
    if action not in ("close", "reframe") or cell not in poses:
        raise ValueError(f"no neck pose for the look {action!r} at {cell!r}")
    return {joint: float(poses[cell][action][joint]) for joint in lp.NECK_JOINTS}


def plan_entry(look_id: str, case: str, action: str, cell: str, poses: dict, *, row: str, rule_id: str | None,
               previous: str | None = None, zooms: tuple = ZOOMS) -> dict:
    """One look of a look plan (look_plan.load_plan checks it in full). Every look captures both zooms: the analyser
    carries zoom OUT's board pose to zoom IN when the grid finder loses it there."""
    entry = {"id": look_id, "case": case, "action": action, "neck": neck_for(action, cell, poses),
             "zooms": list(zooms), "row": row, "rule_id": rule_id}
    if previous is not None:
        entry["previous"] = previous
    return entry


def plan_document(arm: str, looks: list) -> dict:
    return {"version": lp.VERSION, "arm": arm, "looks": list(looks)}


def modelled_seconds(start: dict, goal: dict, zooms: tuple = ZOOMS) -> dict:
    """The modelled time of one look: the head move (none when the neck stays; else at least HEAD_MIN_DURATION_S, at
    least HEAD_STEEP_MIN_DURATION_S for a pitch above HEAD_STEEP_PITCH_DEG, and the largest joint change at no more
    than HEAD_MAX_AVG_SPEED_DEG_S), a zoom command and a settled capture per zoom, and the focus lock of a zoom IN."""
    change = max(abs(goal[j] - start[j]) for j in lp.NECK_JOINTS)
    move = 0.0
    if change > 0:
        move = max(config.HEAD_MIN_DURATION_S, change / config.HEAD_MAX_AVG_SPEED_DEG_S)
        if goal["neck_pitch"] > config.HEAD_STEEP_PITCH_DEG:
            move = max(move, config.HEAD_STEEP_MIN_DURATION_S)
    zoom, focus = ZOOM_COMMAND_S * len(zooms), FOCUS_LOCK_S if "IN" in zooms else 0.0
    capture = len(zooms) * (config.CAPTURE_SETTLE_S + CAPTURE_S)
    return {"move_s": move, "zoom_s": zoom, "focus_s": focus, "capture_s": capture,
            "total_s": move + zoom + focus + capture}
