"""active_looks (S4, #131, sim #271): the pose of a chosen look, the plan document the render script takes, and the
modelled time of a look from the head gate. Pure: no sim, no robot, no motion."""
import pytest

from reachy_ai import config
from reachy_ai.reasoner import active_looks as al
from reachy_ai.reasoner import look_plan as lp

POSES = {"r2c2": {"close": {"neck_roll": 0.0, "neck_pitch": 64.0, "neck_yaw": 0.0},
                  "reframe": {"neck_roll": 0.0, "neck_pitch": 64.0, "neck_yaw": 8.0}},
         "r1c1": {"close": {"neck_roll": 0.0, "neck_pitch": 60.0, "neck_yaw": 18.1},
                  "reframe": {"neck_roll": 0.0, "neck_pitch": 60.0, "neck_yaw": 26.1}}}


def test_a_fresh_look_is_the_board_view_pose_and_aimed_looks_come_from_the_cells_table():
    assert al.neck_for("fresh", "r1c1", POSES) == dict(zip(lp.NECK_JOINTS, config.HEAD_PRESETS["board_view"]))
    assert al.neck_for("close", "r1c1", POSES)["neck_yaw"] == 18.1
    assert al.neck_for("reframe", "r1c1", POSES)["neck_yaw"] == 26.1


def test_no_pose_for_none_an_unknown_cell_or_an_unknown_action():
    for args in (("none", "r2c2"), ("close", "r9c9"), ("teleport", "r2c2")):
        with pytest.raises(ValueError):
            al.neck_for(*args, POSES)


def test_a_chosen_look_becomes_a_plan_entry_that_the_look_plan_accepts():
    entry = al.plan_entry("L1", "up_221_r2c2", "close", "r2c2", POSES, row="K3", rule_id="R2")
    plan = lp.load_plan({"version": lp.VERSION, "arm": "rest", "looks": [entry]}, {"up_221_r2c2"})
    look = plan.looks[0]
    assert (look.action, look.row, look.rule_id, look.zooms) == ("close", "K3", "R2", ("OUT", "IN"))
    assert al.plan_document("rest", [entry])["looks"] == [entry]


def test_a_second_look_names_the_one_before_it():
    entry = al.plan_entry("L2", "up_221_r2c2", "reframe", "r2c2", POSES, row="K3", rule_id="R2", previous="L1")
    assert entry["previous"] == "L1"


def test_a_move_is_at_least_the_gates_minimum_and_longer_above_the_steep_pitch():
    start = {"neck_roll": 0.0, "neck_pitch": 64.0, "neck_yaw": 0.0}
    small = al.modelled_seconds(start, {**start, "neck_yaw": 5.0}, ("OUT", "IN"))
    assert small["move_s"] == config.HEAD_STEEP_MIN_DURATION_S      # target pitch 64 > 55: 3 s at least
    flat = al.modelled_seconds({**start, "neck_pitch": 20.0}, {**start, "neck_pitch": 30.0}, ("OUT",))
    assert flat["move_s"] == config.HEAD_MIN_DURATION_S


def test_a_big_move_is_limited_by_the_gates_speed():
    start = {"neck_roll": 0.0, "neck_pitch": 0.0, "neck_yaw": -45.0}
    goal = {"neck_roll": 0.0, "neck_pitch": 0.0, "neck_yaw": 45.0}
    assert al.modelled_seconds(start, goal, ("OUT",))["move_s"] == pytest.approx(90.0 / config.HEAD_MAX_AVG_SPEED_DEG_S)


def test_no_head_move_costs_no_move_time_and_the_parts_add_up():
    pose = {"neck_roll": 0.0, "neck_pitch": 64.0, "neck_yaw": 0.0}
    cost = al.modelled_seconds(pose, pose, ("OUT", "IN"))
    assert cost["move_s"] == 0.0
    assert cost["zoom_s"] == 2 * al.ZOOM_COMMAND_S and cost["focus_s"] == al.FOCUS_LOCK_S
    assert cost["capture_s"] == 2 * (config.CAPTURE_SETTLE_S + al.CAPTURE_S)
    assert cost["total_s"] == pytest.approx(cost["move_s"] + cost["zoom_s"] + cost["focus_s"] + cost["capture_s"])
    assert al.modelled_seconds(pose, pose, ("OUT",))["focus_s"] == 0.0     # the focus lock is a zoom IN step


def test_the_modelled_constants_are_marked_as_assumptions_until_measured():
    assert "option B" in al.ASSUMED
