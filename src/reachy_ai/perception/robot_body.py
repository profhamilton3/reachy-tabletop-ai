"""The robot's own arm in the picture: a `robot_body` cause for `occluded` and `feature_not_visible` (S1b, sim #271).

The arm's links (upper arm, forearm, hand) are projected into each eye from the arm joint angles recorded with the
capture, and compared with the part's silhouette. Offline: arrays in, numbers out. No SDK, network or motion.

  * Chain. The right arm's forward kinematics and link capsules, restated from reachy-1-2-sim
    `reachy_ai/motion/kinematics.py` (`link_frames`, `link_capsules`) because that package is not importable here (it
    has the same name); `tests/test_robot_body.py` holds the chain to the sim's own function. The hand is one
    capsule of a fixed radius (HAND_RADIUS_M), not the sim's collision tube, which is much wider and is for
    clearance, not for looks.
  * Frames. The sim's world is the board's frame moved by WORLD_ORIGIN_OF_BOARD_M (board origin: the centre
    square's centre on the table top; +X far row, +Y column 1, +Z up, as `part_geometry`). The camera is each eye's
    board pose, already solved from its own empty-board image, so no neck angle or camera mount enters here.
  * No joint angles, no cause. A capture without a full set of arm joints inside their travel gives state
    "unknown": the arm is never guessed.

Not modelled: the head, the chest and the left arm (the sim's robot-geometry segmentation names them separately).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

from reachy_ai.motion import arm_routes
from reachy_ai.perception import part_geometry as pg

#: The sim world's position of the board frame's origin: the centre square (r2c2) on the table top
#: (scenes/FWDCenterLabMCC.yaml: x 0.4318, y 0, surface 0.7405). board = world - this.
WORLD_ORIGIN_OF_BOARD_M = (0.4318, 0.0, 0.7405)
#: The right arm's base in the sim world (reachy_ai/scene/awareness.py ARM_BASE_IN_WORLD, October layout, #192).
ARM_BASE_WORLD_M = (0.206, 0.0, 1.15)
SHOULDER_Y_M = -0.19
UPPER_ARM_M, FOREARM_M, HAND_M = 0.28, 0.25, 0.15
#: Fitted to the sim's robot-geometry labels (scripts/validate_robot_body.py), not the sim's collision capsules (0.035,
#: 0.030, tube): those cover the whole labelled arm but 2 to 3 times its area. These cover about 70 % of the labelled
#: pixels at about 1.8 times the area.
UPPER_ARM_RADIUS_M, FOREARM_RADIUS_M = 0.020, 0.016
#: One hand capsule, sized the same way (the sim's collision tube is 0.044 to 0.135 m).
HAND_RADIUS_M = 0.035
#: The arm and the part count as touching when the arm's pixels cover this many of the part's outline neighbourhood
#: (the part's mask grown by DILATE_PX), in either eye.
MIN_OVERLAP_PX = 25
DILATE_PX = 12
#: How far outside a joint's travel a recorded angle may read before the whole pose is refused.
LIMIT_SLACK_DEG = 1.0
MAX_RADIUS_PX = 600


@dataclass(eq=False)
class Capsule:
    name: str
    a: np.ndarray
    b: np.ndarray
    r: float


@dataclass(frozen=True)
class ArmPose:
    joints_deg: dict            # the seven arm joints by SDK name, degrees
    gripper_deg: Optional[float] = None


def arm_pose_from_meta(meta: dict) -> Optional[ArmPose]:
    """The arm's joint angles from a pair's `arm_context.joints_deg`, or None when any of the seven is missing, not
    a finite number, or outside its joint's travel (a bad read is not an arm pose)."""
    context = (meta or {}).get("arm_context")
    joints = context.get("joints_deg") if isinstance(context, dict) else None
    if not isinstance(joints, dict):
        return None
    out = {}
    for name in arm_routes.ARM_JOINTS:
        value = joints.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return None
        lo, hi = arm_routes.ARM_LIMITS_DEG[name]
        if not lo - LIMIT_SLACK_DEG <= value <= hi + LIMIT_SLACK_DEG:
            return None
        out[name] = float(value)
    gripper = joints.get(arm_routes.GRIPPER_JOINT)
    ok = isinstance(gripper, (int, float)) and not isinstance(gripper, bool) and math.isfinite(gripper)
    return ArmPose(out, float(gripper) if ok else None)


def _rotx(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


def _roty(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def _rotz(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def arm_capsules_world(pose: ArmPose) -> list:
    """The right arm's link capsules in the sim world (the sim's `link_capsules`, tube hand replaced by one capsule)."""
    q = [math.radians(pose.joints_deg[n]) for n in arm_routes.ARM_JOINTS]
    shoulder = np.array(ARM_BASE_WORLD_M) + np.array([0.0, SHOULDER_Y_M, 0.0])
    rot = _roty(q[0]) @ _rotx(q[1]) @ _rotz(q[2])
    elbow = shoulder + rot @ np.array([0.0, 0.0, -UPPER_ARM_M])
    rot = rot @ _roty(q[3]) @ _rotz(q[4])
    wrist = elbow + rot @ np.array([0.0, 0.0, -FOREARM_M])
    rot = rot @ _roty(q[5]) @ _rotx(q[6])
    tip = wrist + rot @ np.array([0.0, 0.0, -HAND_M])
    return [Capsule("upper_arm", shoulder, elbow, UPPER_ARM_RADIUS_M),
            Capsule("forearm", elbow, wrist, FOREARM_RADIUS_M),
            Capsule("hand", wrist, tip, HAND_RADIUS_M)]


def arm_capsules_board(pose: ArmPose) -> list:
    """The same capsules in the board frame."""
    origin = np.array(WORLD_ORIGIN_OF_BOARD_M)
    return [Capsule(c.name, c.a - origin, c.b - origin, c.r) for c in arm_capsules_world(pose)]


def capsule_mask(eye_pose, capsules, shape) -> np.ndarray:
    """Boolean (h, w) mask of raw-frame pixels the capsules cover in one eye: discs along each axis, centred where
    the eye (with its lens distortion) puts the point, with the pinhole radius f * r / depth."""
    mask = np.zeros(shape, np.uint8)
    rotation, tvec = eye_pose.rotation, eye_pose.tvec.ravel()
    focal = float(eye_pose.lens.source[0, 0])
    for cap in capsules:
        length = float(np.linalg.norm(cap.b - cap.a))
        count = max(2, int(math.ceil(length / max(cap.r / 3.0, 1e-3))) + 1)
        points = cap.a + np.linspace(0.0, 1.0, count)[:, None] * (cap.b - cap.a)
        depth = (points @ rotation.T + tvec)[:, 2]
        keep = depth > 0.05
        if not keep.any():
            continue
        pixels = eye_pose.project(points[keep])
        for (u, v), z in zip(pixels, depth[keep]):
            radius = focal * cap.r / z
            if not (math.isfinite(u) and math.isfinite(v)) or abs(u) > 1e5 or abs(v) > 1e5 or radius > MAX_RADIUS_PX:
                continue
            cv2.circle(mask, (int(round(u)), int(round(v))), max(1, int(round(radius))), 1, thickness=-1)
    return mask.astype(bool)


def overlap_px(arm_mask: np.ndarray, part_mask: np.ndarray, dilate_px: int = DILATE_PX) -> int:
    """Arm pixels inside the part's mask grown by `dilate_px`: how much arm sits on or against the part."""
    size = 2 * dilate_px + 1
    near = cv2.dilate(part_mask.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))) > 0
    return int((arm_mask & near).sum())


def assess_capsules(capsules, eye_poses: dict, part_masks: dict) -> dict:
    """{"state": "robot_body" | "clear", "eyes": {eye: {"arm_px", "overlap_px"}}} for projected capsules."""
    eyes = {}
    for eye, part in part_masks.items():
        arm = capsule_mask(eye_poses[eye], capsules, part.shape)
        eyes[eye] = {"arm_px": int(arm.sum()), "overlap_px": overlap_px(arm, part)}
    hit = any(entry["overlap_px"] >= MIN_OVERLAP_PX for entry in eyes.values())
    return {"state": "robot_body" if hit else "clear", "eyes": eyes, "min_overlap_px": MIN_OVERLAP_PX,
            "dilate_px": DILATE_PX}


def assess(pose: Optional[ArmPose], eye_poses: dict, part_masks: dict) -> dict:
    """The robot-body state of one capture: "unknown" without a usable arm pose or an outline, else the projection."""
    if pose is None:
        return {"state": "unknown", "reason": "no arm joint angles were recorded with this capture"}
    if not part_masks:
        return {"state": "unknown", "reason": "no part outline to compare the arm with"}
    result = assess_capsules(arm_capsules_board(pose), eye_poses, part_masks)
    result["arm_deg"] = {**pose.joints_deg, **({} if pose.gripper_deg is None else {"r_gripper": pose.gripper_deg})}
    return result


def board_arm_capsules(capsules, eye_poses: dict, lenses: dict, shape, rig) -> dict:
    """K4b (owner, 2026-12-03): is the board lost in an eye while the arm covers the board's region there?

    `eye_poses`: eye -> the board pose found at any zoom, or None. A lost eye gets the other eye's pose through the
    stereo `rig` ((R, T), x_right = R x_left + T; `lenses`: eye -> that eye's lens), and the projected arm is
    compared with the board's region (the taped grid's outer square) in it. States: "board_found" (no eye lost),
    "board_lost_arm_covers" (an eye lost and at least MIN_OVERLAP_PX arm pixels on its board region), "board_lost"
    (lost, the arm not over the region), "unknown" (lost, but no pose to project with: both eyes lost, or no rig)."""
    lost = [eye for eye, pose in eye_poses.items() if pose is None]
    eyes = {eye: {"lost": eye in lost} for eye in eye_poses}
    if not lost:
        return {"state": "board_found", "eyes": eyes}
    found = next((eye for eye, pose in eye_poses.items() if pose is not None), None)
    if found is None:
        return {"state": "unknown", "reason": "the board has no pose in either eye to project the arm with",
                "eyes": eyes}
    if rig is None:
        return {"state": "unknown", "reason": "no stereo rig to carry the other eye's pose over", "eyes": eyes}
    covered = False
    for eye in lost:
        derived = pg.pose_in_other_eye(eye_poses[found], lenses[eye], *rig)
        region = derived.board_mask(shape, 0.02)
        px = int((capsule_mask(derived, capsules, shape) & region).sum())
        eyes[eye].update(pose_from=found, arm_px_on_board=px)
        covered = covered or px >= MIN_OVERLAP_PX
    return {"state": "board_lost_arm_covers" if covered else "board_lost", "eyes": eyes,
            "min_overlap_px": MIN_OVERLAP_PX}


def board_arm(pose: Optional[ArmPose], eye_poses: dict, lenses: dict, shape, rig) -> dict:
    """board_arm_capsules from joint angles. "unknown" without a usable arm pose when an eye is lost; a board found
    in both eyes needs no arm."""
    if all(p is not None for p in eye_poses.values()):
        return {"state": "board_found", "eyes": {eye: {"lost": False} for eye in eye_poses}}
    if pose is None:
        return {"state": "unknown", "reason": "no arm joint angles were recorded with this capture",
                "eyes": {eye: {"lost": p is None} for eye, p in eye_poses.items()}}
    return board_arm_capsules(arm_capsules_board(pose), eye_poses, lenses, shape, rig)
