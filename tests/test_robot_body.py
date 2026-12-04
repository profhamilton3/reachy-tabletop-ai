"""The robot_body cause (S1b, #137 area): the arm's links projected into each eye from the joint angles recorded with
the capture. Offline: synthetic cameras and the parity of the arm chain with the sim's kinematics when a checkout is
at hand. A bundle without joint angles is `unknown`, never guessed."""
import json
import os
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

from reachy_ai.perception import part_geometry as pg
from reachy_ai.perception import robot_body as rb

ROOT = Path(__file__).resolve().parents[1]
SIM = Path(os.environ.get("REACHY_SIM_REPO", Path.home() / "reachy-1-2-sim"))
REST = {"r_shoulder_pitch": 10.5, "r_shoulder_roll": 15.0, "r_arm_yaw": -55.0, "r_elbow_pitch": -81.0,
        "r_forearm_yaw": 84.5, "r_wrist_pitch": -4.5, "r_wrist_roll": -17.5}
TRANSPORT = {"r_shoulder_pitch": 3.56, "r_shoulder_roll": -2.59, "r_arm_yaw": 25.22, "r_elbow_pitch": -119.44,
             "r_forearm_yaw": 0.62, "r_wrist_pitch": 25.58, "r_wrist_roll": 35.07}


def top_down_eye(height_m=1.0, focal=400.0):
    """An eye 1 m above the board centre looking straight down (board +X is image right, +Y image up)."""
    k = np.array([[focal, 0, 320.0], [0, focal, 240.0], [0, 0, 1.0]])
    lens = pg.EyeLens("left", k, np.zeros(5), k)
    rotation = np.diag([1.0, -1.0, -1.0])
    tvec = -rotation @ np.array([0.0, 0.0, height_m])
    return pg.BoardPoseEye(lens, cv2.Rodrigues(rotation)[0], tvec.reshape(3, 1), 0.1, 40, 0.0635)


def pose_of(joints, gripper=20.0):
    return rb.ArmPose(joints_deg=dict(joints), gripper_deg=gripper)


# --- reading the joint angles ----------------------------------------------------------------------------

def test_arm_pose_is_read_from_the_pairs_arm_context():
    meta = {"arm_context": {"joints_deg": {**REST, "r_gripper": 19.0}}}
    pose = rb.arm_pose_from_meta(meta)
    assert pose.joints_deg == REST and pose.gripper_deg == 19.0


@pytest.mark.parametrize("meta", [
    {}, {"arm_context": None}, {"arm_context": {"joints_deg": {}}},
    {"arm_context": {"joints_deg": {k: v for k, v in REST.items() if k != "r_elbow_pitch"}}},
    {"arm_context": {"joints_deg": {**REST, "r_elbow_pitch": float("nan")}}},
    {"arm_context": {"joints_deg": {**REST, "r_elbow_pitch": "x"}}},
    {"arm_context": {"joints_deg": {**REST, "r_elbow_pitch": 40.0}}},   # outside the joint's travel: a bad read
])
def test_missing_or_unusable_joint_angles_give_no_pose(meta):
    assert rb.arm_pose_from_meta(meta) is None


# --- the chain and the camera ----------------------------------------------------------------------------

def test_the_chain_in_the_board_frame_starts_at_the_shoulder():
    caps = {c.name: c for c in rb.arm_capsules_board(pose_of(REST))}
    assert set(caps) == {"upper_arm", "forearm", "hand"}
    # shoulder: world (0.206, -0.19, 1.15); board origin is world (0.4318, 0, 0.7405)
    assert np.allclose(caps["upper_arm"].a, (0.206 - 0.4318, -0.19, 1.15 - 0.7405), atol=1e-6)
    assert np.allclose(caps["upper_arm"].b, caps["forearm"].a) and np.allclose(caps["forearm"].b, caps["hand"].a)


@pytest.mark.skipif(not (SIM / "src" / "reachy_ai" / "motion" / "kinematics.py").exists(), reason="no sim checkout")
@pytest.mark.parametrize("joints", [REST, TRANSPORT])
def test_the_chain_matches_the_sims_kinematics(joints):
    """Held to the sim's `link_capsules` (the same arm), run in its own interpreter: both packages are called
    reachy_ai."""
    code = ("import sys, json; sys.path[:0] = [sys.argv[1] + '/src']\n"
            "from reachy_ai.motion import kinematics as K\n"
            "q = json.loads(sys.argv[2])\n"
            "print(json.dumps([[n, list(a), list(b)] for n, a, b, r in K.link_capsules(q, 'right', 20.0)]))\n")
    names = ("r_shoulder_pitch", "r_shoulder_roll", "r_arm_yaw", "r_elbow_pitch", "r_forearm_yaw",
             "r_wrist_pitch", "r_wrist_roll")
    out = subprocess.run([sys.executable, "-c", code, str(SIM), json.dumps([joints[n] for n in names])],
                         capture_output=True, text=True, check=True).stdout
    offset = np.array(rb.WORLD_ORIGIN_OF_BOARD_M)
    mine = {c.name: c for c in rb.arm_capsules_board(pose_of(joints))}
    for name, a, b in json.loads(out):
        assert np.allclose(mine[name].a, np.array(a) - offset, atol=1e-6), name
        assert np.allclose(mine[name].b, np.array(b) - offset, atol=1e-6), name


def test_a_capsule_over_the_board_centre_projects_to_the_image_centre():
    capsule = rb.Capsule("hand", np.array([0.0, 0.0, 0.5]), np.array([0.0, 0.0, 0.5]), 0.05)
    mask = rb.capsule_mask(top_down_eye(), [capsule], (480, 640))
    ys, xs = np.nonzero(mask)
    assert mask.dtype == bool and abs(xs.mean() - 320) < 2 and abs(ys.mean() - 240) < 2
    expected = np.pi * (400 * 0.05 / 0.5) ** 2          # f * r / depth = 40 px radius
    assert abs(mask.sum() - expected) / expected < 0.1


def test_a_capsule_behind_the_camera_or_off_frame_draws_nothing():
    behind = rb.Capsule("hand", np.array([0.0, 0.0, 1.5]), np.array([0.1, 0.0, 1.5]), 0.05)
    far_off = rb.Capsule("hand", np.array([3.0, 3.0, 0.5]), np.array([3.1, 3.0, 0.5]), 0.05)
    assert not rb.capsule_mask(top_down_eye(), [behind, far_off], (480, 640)).any()


def test_a_long_capsule_covers_the_line_between_its_ends():
    capsule = rb.Capsule("forearm", np.array([-0.1, 0.0, 0.5]), np.array([0.1, 0.0, 0.5]), 0.03)
    mask = rb.capsule_mask(top_down_eye(), [capsule], (480, 640))
    assert mask[240, 320 - 80] and mask[240, 320 + 80] and not mask[240 + 60, 320]   # +X is image right


# --- the assessment --------------------------------------------------------------------------------------

def part_mask_at(row, col, half=12):
    mask = np.zeros((480, 640), bool)
    mask[row - half:row + half, col - half:col + half] = True
    return mask


def test_no_joint_angles_is_unknown_and_never_robot_body():
    result = rb.assess(None, {"left": top_down_eye()}, {"left": part_mask_at(240, 320)})
    assert result["state"] == "unknown" and "joint" in result["reason"]


def test_an_arm_beside_the_part_is_a_robot_body_and_a_far_one_is_clear():
    eye = top_down_eye()
    near = rb.Capsule("hand", np.array([0.0, 0.0, 0.5]), np.array([0.0, 0.0, 0.5]), 0.05)   # covers 240,320 +-40
    far = rb.Capsule("hand", np.array([0.0, 0.0, 0.5]), np.array([0.0, 0.0, 0.5]), 0.05)
    part_beside = part_mask_at(240, 320 + 52)      # touches the arm's edge once dilated
    part_away = part_mask_at(240, 320 + 160)
    hit = rb.assess_capsules([near], {"left": eye}, {"left": part_beside})
    miss = rb.assess_capsules([far], {"left": eye}, {"left": part_away})
    assert hit["state"] == "robot_body" and hit["eyes"]["left"]["overlap_px"] >= rb.MIN_OVERLAP_PX
    assert miss["state"] == "clear" and miss["eyes"]["left"]["overlap_px"] == 0


def test_either_eye_is_enough_and_each_eye_is_reported():
    eye = top_down_eye()
    cap = rb.Capsule("hand", np.array([0.0, 0.0, 0.5]), np.array([0.0, 0.0, 0.5]), 0.05)
    result = rb.assess_capsules([cap], {"left": eye, "right": eye},
                                {"left": part_mask_at(240, 320), "right": part_mask_at(240, 560)})
    assert result["state"] == "robot_body"
    assert result["eyes"]["left"]["overlap_px"] > 0 and result["eyes"]["right"]["overlap_px"] == 0


def test_rest_is_out_of_the_boards_view_and_transport_is_over_it():
    """With the arm at REST the part is clear of the arm by a wide margin; the body projects away from the board."""
    caps_rest = rb.arm_capsules_board(pose_of(REST))
    caps_transport = rb.arm_capsules_board(pose_of(TRANSPORT))
    assert max(c.b[2] for c in caps_rest) < 0.30           # the hand rests low
    assert caps_transport[-1].a[2] > 0.15                   # the wrist hovers over the board
    assert abs(caps_transport[-1].b[0]) < 0.12 and abs(caps_transport[-1].b[1]) < 0.12


# --- a lost board under the arm (K4b, E1 2026-12-03) -----------------------------------------------------

SIM_RIG = (np.eye(3), np.array([-0.0725, 0.0, 0.0]))     # x_right = R x_left + T, as StereoGeometry("sim")


def eye_named(name):
    pose = top_down_eye()
    return pg.BoardPoseEye(pg.EyeLens(name, pose.lens.source, pose.lens.distortion, pose.lens.pinhole),
                           pose.rvec, pose.tvec, pose.rms_px, pose.corners, pose.half_m)


def over_board(radius=0.05, at=(0.0, 0.0)):
    return rb.Capsule("hand", np.array([*at, 0.5]), np.array([*at, 0.5]), radius)


def test_the_other_eyes_pose_follows_from_the_stereo_rig_both_ways():
    left, right_lens = eye_named("left"), eye_named("right").lens
    right = pg.pose_in_other_eye(left, right_lens, *SIM_RIG)
    assert right.lens.eye == "right"
    # the right camera sits 72.5 mm along +x of the left one (the sim's rig: T = -0.0725)
    assert np.allclose(right.camera_position(), left.camera_position() + (0.0725, 0, 0), atol=1e-9)
    back = pg.pose_in_other_eye(right, left.lens, *SIM_RIG)
    assert np.allclose(back.rvec, left.rvec, atol=1e-9) and np.allclose(back.tvec, left.tvec, atol=1e-9)


def test_a_pose_cannot_be_carried_to_the_eye_it_already_is():
    left = eye_named("left")
    with pytest.raises(ValueError):
        pg.pose_in_other_eye(left, left.lens, *SIM_RIG)


def test_a_board_found_in_both_eyes_needs_no_arm_check():
    result = rb.board_arm_capsules([over_board()], {"left": eye_named("left"), "right": eye_named("right")},
                                   {}, (480, 640), SIM_RIG)
    assert result["state"] == "board_found" and not result["eyes"]["left"]["lost"]


def test_a_lost_board_with_the_arm_over_its_region_is_reported_as_covered():
    lenses = {"left": eye_named("left").lens, "right": eye_named("right").lens}
    result = rb.board_arm_capsules([over_board()], {"left": eye_named("left"), "right": None}, lenses,
                                   (480, 640), SIM_RIG)
    assert result["state"] == "board_lost_arm_covers"
    right = result["eyes"]["right"]
    assert right["lost"] and right["pose_from"] == "left" and right["arm_px_on_board"] >= rb.MIN_OVERLAP_PX


def test_a_lost_board_with_the_arm_away_from_it_is_just_lost():
    lenses = {"left": eye_named("left").lens, "right": eye_named("right").lens}
    result = rb.board_arm_capsules([over_board(at=(2.0, 2.0))], {"left": eye_named("left"), "right": None},
                                   lenses, (480, 640), SIM_RIG)
    assert result["state"] == "board_lost" and result["eyes"]["right"]["arm_px_on_board"] == 0


def test_a_lost_board_in_both_eyes_or_without_a_rig_is_unknown():
    lenses = {"left": eye_named("left").lens, "right": eye_named("right").lens}
    both = rb.board_arm_capsules([over_board()], {"left": None, "right": None}, lenses, (480, 640), SIM_RIG)
    assert both["state"] == "unknown" and "pose" in both["reason"]
    no_rig = rb.board_arm_capsules([over_board()], {"left": eye_named("left"), "right": None}, lenses, (480, 640),
                                   None)
    assert no_rig["state"] == "unknown" and "stereo" in no_rig["reason"]


def test_board_arm_is_unknown_without_joint_angles_and_never_guessed():
    result = rb.board_arm(None, {"left": eye_named("left"), "right": None}, {}, (480, 640), SIM_RIG)
    assert result["state"] == "unknown" and "joint" in result["reason"]
    found = rb.board_arm(None, {"left": eye_named("left"), "right": eye_named("right")}, {}, (480, 640), SIM_RIG)
    assert found["state"] == "board_found"       # nothing lost, so no arm is needed
