import math
import os
import warnings

REACHY_IP: str = os.environ.get("REACHY_IP", "")
REACHY_ENABLE_MOTION: bool = os.environ.get("REACHY_ENABLE_MOTION", "false").lower() == "true"
REACHY_SDK_VERSION: str = "1"  # always v1 for Reachy 1.2

CORAL_MODEL_PATH: str = os.environ.get("CORAL_MODEL_PATH", "data/models/efficientdet_lite2.tflite")
CONFIDENCE_THRESHOLD: float = float(os.environ.get("CONFIDENCE_THRESHOLD", "0.7"))

ANTHROPIC_API_KEY: str = os.environ.get("ANTHROPIC_API_KEY", "")
PLANNER_MODEL: str = "claude-sonnet-4-6"

STEREO_CALIBRATION_PATH: str = os.environ.get(
    "STEREO_CALIBRATION_PATH", "data/calibration/stereo_params.json"
)

# The reasoner's decision memory (#82). Under outputs/, which is never committed.
DECISION_STORE_PATH: str = os.environ.get("DECISION_STORE_PATH", "outputs/decisions/decisions.sqlite")
# The viewer's "Add to scene memory" (#101, sim only); the memory keeps its scene documents beside it.
SCENE_MEMORY_PATH: str = os.environ.get("SCENE_MEMORY_PATH", "outputs/scene_memory/scene_memory.sqlite")

WORKSPACE_X_MIN: float = 0.20   # metres from robot base
WORKSPACE_X_MAX: float = 0.80
WORKSPACE_Y_MIN: float = -0.40
WORKSPACE_Y_MAX: float = 0.40
WORKSPACE_Z_MIN: float = -0.10  # below table surface
WORKSPACE_Z_MAX: float = 0.35   # above table

# --- Head (neck) motion for vision data capture (#28; owner decision 2026-10-20) -----------------------
# Neck joint space of reachy_sdk 0.7.0, degrees, as written to head.joints.<name>.goal_position:
# positive pitch looks down, positive yaw turns to the robot's left. Presets are neck angles, not
# look_at points: the October board needs ~69 deg of pitch to centre a cell, past the neck's stop.
NECK_JOINTS: tuple[str, ...] = ("neck_roll", "neck_pitch", "neck_yaw")

# Conservative limits, well inside the travel. The SDK publishes no limits; the travel is the URDF's,
# as compiled in reachy-1-2-sim native_mujoco/model/reachy_1_2.xml: roll +-0.8 rad (+-45.8 deg), pitch
# -0.8..1.13 rad (-45.8..+64.7 deg), yaw +-2.79 rad (+-159.9 deg). Pitch +64 is the sim's
# gaze.PITCH_LIMITS upper bound and BOARD_VIEW, 0.7 deg inside the stop: any lower cap refuses the only
# pose that shows all nine cells (reachy-1-2-sim ADR-0010 section 5). Owner-set 2026-10-20.
NECK_LIMITS_DEG: dict[str, tuple[float, float]] = {
    "neck_roll": (-15.0, 15.0),
    "neck_pitch": (-20.0, 64.0),
    "neck_yaw": (-45.0, 45.0),
}
HEAD_MIN_DURATION_S: float = 1.5          # every head move; with the limits above this bounds the speed
HEAD_STEEP_PITCH_DEG: float = 55.0        # a move to a pitch above this ...
HEAD_STEEP_MIN_DURATION_S: float = 3.0    # ... takes at least this long
HEAD_DEFAULT_DURATION_S: float = 3.0
HEAD_MAX_AVG_SPEED_DEG_S: float = 30.0    # largest joint change / duration; needs the present angles
HEAD_UNKNOWN_START_MIN_DURATION_S: float = 3.0  # without the present angles the speed cannot be checked
HEAD_READBACK_SETTLE_S: float = 0.3       # after a move, before the neck read-back
CAPTURE_SETTLE_S: float = 0.5             # frames must be observed this long after a zoom/head command ends
NECK_READBACK_TOLERANCE_DEG: float = 3.0  # capture refused if any neck joint is further off its command

# Named head poses (roll, pitch, yaw), degrees. board_view is reachy-1-2-sim gaze.BOARD_VIEW: all nine
# cells in both eyes in the October layout (ADR-0010 section 5). The three approach poses step the first
# robot session up to it (20 deg first: a small move that shows the head tilts DOWN). The six sweep
# poses: on the sim, board_view and yaw_left_5 are analysable; the rest wait on the finder follow-up (#41).
# They vary yaw and roll only, all at pitch 64: the chest hides the near row of cells at lower pitch, and
# 64 is the stop. Pinhole frame margins at pitch 64 (without the chest) are 66 px at yaw 0, 49 at +-5,
# 38 at +-8 and 14 at +-15, so the old +-15 deg and 56 deg poses were too tight (see DATA_CAPTURE.md).
# gripper_view (#27): the neck angles that centre the right gripper's tip at REST, inside the limits above,
# from the sim's own forward kinematics and head cameras (offline MuJoCo, FWDCenterLabSivaPool: tip 7.5 deg
# off the optical axis, every finger point in both frames at every gripper angle, 167 px margin). Not from
# reachy-1-2-sim gaze.py: its pinhole model applies yaw about the world Z, the model's neck applies it last,
# and the two disagree at yaw -38. Pitch is the +64 stop, as for board_view. The real hand rests where the
# real arm rests: check it in the live view.
HEAD_PRESETS: dict[str, tuple[float, float, float]] = {
    "neutral": (0.0, 0.0, 0.0),
    "board_approach_20": (0.0, 20.0, 0.0),
    "board_approach_55": (0.0, 55.0, 0.0),
    "board_approach_60": (0.0, 60.0, 0.0),
    "board_view": (0.0, 64.0, 0.0),
    "sweep_yaw_right_5": (0.0, 64.0, -5.0),
    "sweep_yaw_left_5": (0.0, 64.0, 5.0),
    "sweep_yaw_right_8": (0.0, 64.0, -8.0),
    "sweep_yaw_left_8": (0.0, 64.0, 8.0),
    "sweep_roll_right_5": (-5.0, 64.0, 0.0),
    "sweep_roll_left_5": (5.0, 64.0, 0.0),
    "gripper_view": (0.0, 64.0, -38.0),
}

# Box a head look_at(x, y, z) point must lie in. SDK torso frame (reachy_sdk head.look_at: X forward,
# Y left, Z up, metres; origin on the shoulder line). Separate from the arm's WORKSPACE_* above, which
# stays unchanged. The October board surface is about 0.41 m below the shoulder line and spans
# x -0.046..0.541 (reachy-1-2-sim #185 and ADR-0010: torso at (0.206, 0, 1.15) in the scene, board
# x 0.16..0.747, surface 0.7405); the grid centre is about (0.226, 0, -0.41).
HEAD_LOOK_AT_X_MIN: float = -0.05
HEAD_LOOK_AT_X_MAX: float = 0.80
HEAD_LOOK_AT_Y_MIN: float = -0.40
HEAD_LOOK_AT_Y_MAX: float = 0.40
HEAD_LOOK_AT_Z_MIN: float = -0.45
HEAD_LOOK_AT_Z_MAX: float = 0.35

# --- Gripper (r_gripper) motion for gripper calibration (#27 Part A; owner decision 2026-10-22) ----------
# Degrees as written to joints.r_gripper.goal_position. The sim's gripper runs -68.8 (open) .. +20.05
# (shut): reachy-1-2-sim native_mujoco/model/reachy_1_2.xml r_gripper range -1.2..+0.35 rad, and its
# validated release opens to -68. Nobody has measured the real one; Part A measures it, so these are the
# OUTER bounds a command may ask for, not a claim about the robot. Sweep targets stay inside them.
GRIPPER_JOINT: str = "r_gripper"
GRIPPER_LIMITS_DEG: tuple[float, float] = (-68.8, 20.05)
GRIPPER_MAX_STEP_DEG: float = 10.0        # largest |target - present| of one confirmed move
GRIPPER_STEP_MARGIN_DEG: float = 0.5      # read-back noise: the shut stop is +20.05, the first target is +10
# Conservative proposals for Siva to confirm (#27 "Stage 1 torque and speed limits"): no datasheet is in
# the repo. joint.speed_limit is deg/s and joint.torque_limit is percent in reachy_sdk 0.7.0 (joint.py,
# docs of the Joint class); the sim models the same two registers (reachy-1-2-sim ACTUATOR_MODEL.md).
GRIPPER_MAX_SPEED_DEG_S: float = 20.0
GRIPPER_MAX_TORQUE_PCT: float = 30.0
GRIPPER_SWEEP_SPEED_DEG_S: float = 10.0   # a 10 deg step takes about 1 s
GRIPPER_SWEEP_TORQUE_PCT: float = 20.0
GRIPPER_MAX_TEMP_C: float = 55.0          # abort above; stock Dynamixel shutdown temperatures are 70-80 C
GRIPPER_MAX_LOAD: float = 40.0            # |present_load| in the SDK's units; the Joint docs call it unreliable
# The force sensor is read relative to its Stage 0 zero. 3.0 is #27's default FORCE_GRASP_THRESHOLD_N: an
# EMPTY sweep that reads this much is touching something. The sensor's units on the robot are unconfirmed.
GRIPPER_MAX_FORCE: float = 3.0
GRIPPER_FOLLOW_TOL_DEG: float = 2.0       # a move has reached its target within this
GRIPPER_SETTLE_S: float = 0.4             # inside the tolerance this long, then the move counts as reached
GRIPPER_STALL_WINDOW_S: float = 1.0       # no progress for this long, short of the target: an end stop
GRIPPER_STALL_MIN_PROGRESS_DEG: float = 0.5
GRIPPER_STEP_TIMEOUT_S: float = 8.0       # a move that has neither reached nor stalled by now is aborted
GRIPPER_SAMPLE_HZ: float = 20.0
GRIPPER_SAMPLE_CAP: int = 400             # samples kept per move (8 s at 20 Hz = 160)
GRIPPER_SWEEP_OPEN_DEG: tuple[float, ...] = (10.0, 0.0, -10.0, -20.0, -30.0, -40.0, -50.0, -60.0, -68.0)
GRIPPER_SWEEP_SHUT_DEG: tuple[float, ...] = (-60.0, -50.0, -40.0, -30.0, -20.0, -10.0, 0.0, 10.0, 20.0)

# --- Arm records: which rig a clearance record was flown for (#66, A0; docs/design/arm-motion.md section 3.2) ---
# A record names the physical lab and its October twins by ARM_RIG_LAYOUT_ID, and the arm mount by ARM_MOUNT_ID.
# It also names the sim scene it was flown in (rig.scene_name, scene_sha256, scene_revision): the sim scene is
# evidence for the record, not part of the rig identity. The robot plays a route only with a record that matches
# both ids here.
ARM_RIG_LAYOUT_ID: str = "fwd-center-lab"
ARM_MOUNT_ID: str = "october-2026"

# --- Arm motion (#66, A1/A2; docs/design/arm-motion.md sections 4 and 5). Proposed defaults, OD-A1..A3. ---
# Nothing here lets the arm move by itself: `safety.arm_gate_check` still needs a passing sim record, a confirm,
# REACHY_ENABLE_MOTION and the rest of section 5, and the viewer has no arm thread yet (A3).
ARM_ALLOWED_PURPOSES: tuple[str, ...] = ()   # route purposes the owner decisions cover; "gripper_calibration" is added
#                                              here by the commit that carries the Part B decision (D1), not before
ARM_MAX_AVG_SPEED_DEG_S: float = 10.0     # a leg's largest joint change / its duration (OD-A1)
ARM_FIRST_RUN_SPEED_DEG_S: float = 5.0    # the first robot run of each route
ARM_MAX_GOAL_STEP_DEG: float = 0.5        # no streamed goal moves a joint further than this from the previous one
ARM_START_TOL_DEG: float = 3.0            # the present read-back must be this close to a leg's start pose
ARM_REST_TOL_DEG: float = 3.0             # power-on and release are allowed only this close to the route's REST
ARM_FOLLOW_TOL_DEG: float = 6.0           # |present - goal| on a gross joint ...
ARM_FOLLOW_WINDOW_S: float = 0.25         # ... for this long aborts the leg ('following')
ARM_READBACK_CRITICAL_TOL_DEG: float = 3.0   # gross joints and wrist pitch must arrive within this
ARM_READBACK_WEAK_TOL_DEG: float = 8.0       # forearm yaw and wrist roll: reported against this, not gated
ARM_SETTLE_S: float = 1.0                 # after the last goal, wait this long for the read-back to arrive
ARM_TIMEOUT_FACTOR: float = 2.0           # a leg times out after factor x its duration ...
ARM_TIMEOUT_EXTRA_S: float = 3.0          # ... plus this
ARM_MAX_TEMP_C: float = 55.0              # any arm joint over this before or during a leg (as the gripper)
ARM_MAX_LOAD: float = 40.0                # |present_load| in the SDK's units, any arm joint
ARM_FK_TOL_M: float = 0.03                # the REST read-back's FK tip against the record's REST tip (item 8)
ARM_BOARD_CLEARANCE_CM: float = 9.0       # a leg this close to the board (the record's cap) triggers item 7
ARM_HEAD_FOLLOW_DIFF_DEG: float = 10.0   # SDK head IK vs the record's neck angles: logged above this

# --- Pre-capture health check (health/precapture.py) ---------------------------------------------------
# The robot's clock against the workstation's: a capture procedure is refused when they differ by more than
# this. The robot's ROS logs show boot-time clock steps of up to 64 s (Reachy-Lab reachy-1-2-ros findings 3.6).
PRECAPTURE_MAX_CLOCK_OFFSET_DEFAULT_S: float = 2.0
PRECAPTURE_MAX_CLOCK_OFFSET_CEILING_S: float = 600.0


def precapture_max_clock_offset_s(raw: str | None = None) -> float:
    """The clock limit from `REACHY_MAX_CLOCK_OFFSET_S` (or `raw`). A value that is not a finite number in
    (0, 600] is ignored with a warning and the default is used: a typo must not break the import of this module
    (and with it the safety gate), and `nan` or `inf` must not switch the check off."""
    if raw is None:
        raw = os.environ.get("REACHY_MAX_CLOCK_OFFSET_S")
    if raw is None or not raw.strip():
        return PRECAPTURE_MAX_CLOCK_OFFSET_DEFAULT_S
    try:
        value = float(raw)
    except ValueError:
        value = float("nan")
    if not (math.isfinite(value) and 0.0 < value <= PRECAPTURE_MAX_CLOCK_OFFSET_CEILING_S):
        warnings.warn(f"REACHY_MAX_CLOCK_OFFSET_S={raw!r} is not a number of seconds in (0, "
                      f"{PRECAPTURE_MAX_CLOCK_OFFSET_CEILING_S:g}]; using {PRECAPTURE_MAX_CLOCK_OFFSET_DEFAULT_S:g}",
                      RuntimeWarning, stacklevel=2)
        return PRECAPTURE_MAX_CLOCK_OFFSET_DEFAULT_S
    return value


PRECAPTURE_MAX_CLOCK_OFFSET_S: float = precapture_max_clock_offset_s()
PRECAPTURE_FRAME_TIMEOUT_S: float = 2.0   # each eye must deliver a new frame within this
PRECAPTURE_READ_TIMEOUT_S: float = 2.0    # each SDK read (and the clock round trip) is bounded by this
