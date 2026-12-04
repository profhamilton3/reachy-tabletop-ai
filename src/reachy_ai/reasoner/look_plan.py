"""The look plan (S3, #130, sim #271): which re-looks to render, each with an explicit neck pose and zoom.

Pure and offline: no sim, no SDK, no motion. `scripts/sim_render_part_cases.py --look-plan` reads a plan through
`load_plan`, which refuses, before anything is rendered:
  * a look without its own neck pose (all three joints) and zoom list, or an action other than fresh, close, reframe;
  * a pose outside the #273 margin: pitch at most 64.0 deg, and every joint at least 0.7 deg inside its MJCF stop;
  * a case that is not a rendered development case, and a held-out combination (config/disposition/split_v0.yaml,
    unfrozen: the combinations are the proposed ones) even if the case happens to be known.

A plan also names the arm condition: "rest" (the arm as the sim starts it) or "parked_d5", the owner's D5 framing
condition (2026-12-03), development cases only. Each look's empty-board reference is keyed by pose and arm condition
(`pose_key`), because the analyser fits the board from an empty reference at the same head pose and zoom, and an arm
in the picture belongs in that reference too. `provenance` is the record kept in each look's case.json and in the
run's looks.json.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

VERSION = "look_plan_v0"
ACTIONS = ("fresh", "close", "reframe")
ZOOMS = ("OUT", "IN")
ARM_CONDITIONS = ("rest", "parked_d5", "parked_d5_v1")
NECK_JOINTS = ("neck_roll", "neck_pitch", "neck_yaw")

#: The neck's MJCF travel in degrees (reachy-1-2-sim native_mujoco/joint_map.py, JOINT_TABLE, in radians:
#: roll +-0.80, pitch -0.80 .. +1.13, yaw +-2.79).
NECK_LIMITS_DEG = {"neck_roll": (math.degrees(-0.8), math.degrees(0.8)),
                   "neck_pitch": (math.degrees(-0.8), math.degrees(1.13)),
                   "neck_yaw": (math.degrees(-2.79), math.degrees(2.79))}
#: #273: every look pose is this far inside each stop, and the pitch is at most PITCH_MAX_DEG.
LIMIT_MARGIN_DEG = 0.7
PITCH_MAX_DEG = 64.0

#: D5 (owner, 2026-12-03). The pose is PROPOSED, and fixed here before any validation render: 30 % of the way from
#: the taught PICK_SAFE pose to the taught TRANSPORT pose (arm_routes.json), joint by joint. The hand hovers over the
#: board's right-hand column and the forearm crosses its edge, so the arm's body blocks part of the board from
#: board_view at zoom OUT. Tried and rejected: TRANSPORT, B2_PLACE and a 50 % blend hide so much of the board that the
#: analyser's grid finder cannot find it (nothing is measured); PICK_SAFE and PICK block almost none of it. The joint
#: angles actually reached are recorded with every case.
PARKED_ARM = {
    "name": "d5_parked_v0", "condition": "parked_d5",
    "decision": "D5 (owner, 2026-12-03): the right arm parked over the board; development cases only, matching no "
                "held-out entry; chosen so the arm's body blocks part of the board from board_view at zoom OUT, "
                "recorded with its joint angles, fixed before any render.",
    "joints_deg": {"r_shoulder_pitch": 11.01, "r_shoulder_roll": 0.18, "r_arm_yaw": -3.88, "r_elbow_pitch": -103.02,
                   "r_forearm_yaw": -2.03, "r_wrist_pitch": -4.63, "r_wrist_roll": 30.46},
    "gripper_deg": None,        # not commanded: the arm's own start value, read back
}

#: Owner decision F1 (2026-12-04, S5, #132): a second D5 condition, fixed before any set render. It is the 50 % blend
#: of PICK_SAFE to TRANSPORT that #138 tried, chosen to exercise `reframe` (K4b), because d5_parked_v0 never loses
#: the board. Joint by joint from arm_routes.json, to 0.01 deg. Condition name: "parked_d5_v1".
PARKED_ARM_V1 = {
    "name": "d5_parked_v1", "condition": "parked_d5_v1",
    "decision": "F1 (owner, 2026-12-04): the second D5 arm condition, the 50 % blend of PICK_SAFE to TRANSPORT, "
                "chosen to exercise reframe (K4b); development cases only, fixed before any set render.",
    "joints_deg": {"r_shoulder_pitch": 8.88, "r_shoulder_roll": -0.61, "r_arm_yaw": 4.43, "r_elbow_pitch": -107.71,
                   "r_forearm_yaw": -1.27, "r_wrist_pitch": 4.0, "r_wrist_roll": 31.77},
    "gripper_deg": None,
}
#: arm condition -> the parked pose (rest has none)
PARKED_ARMS = {"parked_d5": PARKED_ARM, "parked_d5_v1": PARKED_ARM_V1}

_LOOK_REQUIRED = ("id", "case", "action", "neck", "zooms")
_LOOK_OPTIONAL = ("row", "rule_id", "previous")
_PLAN_KEYS = ("version", "arm", "looks")
_CASE = re.compile(r"^(up|yaw|lying|tilted|occluded|pool)_(.+)$")


class LookPlanError(ValueError):
    """A plan or a pose that must not be rendered."""


@dataclass(frozen=True)
class Look:
    id: str
    case: str
    action: str
    neck: dict
    zooms: tuple
    row: Optional[str] = None
    rule_id: Optional[str] = None
    previous: Optional[str] = None


@dataclass(frozen=True)
class Plan:
    version: str
    arm: str
    looks: tuple
    sha256: str


def check_pose(neck: dict, limits: dict = NECK_LIMITS_DEG) -> None:
    """Refuse a neck pose that is missing a joint, not a number, over PITCH_MAX_DEG, or less than LIMIT_MARGIN_DEG
    inside any stop."""
    if not isinstance(neck, dict) or set(neck) != set(NECK_JOINTS):
        raise LookPlanError(f"neck must name exactly {', '.join(NECK_JOINTS)}, not {neck!r}")
    for joint in NECK_JOINTS:
        value = neck[joint]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise LookPlanError(f"neck {joint} must be a finite number, not {value!r}")
    if neck["neck_pitch"] > PITCH_MAX_DEG:
        raise LookPlanError(f"neck_pitch {neck['neck_pitch']} is over {PITCH_MAX_DEG} (#273)")
    for joint in NECK_JOINTS:
        lo, hi = limits[joint]
        if not lo + LIMIT_MARGIN_DEG <= neck[joint] <= hi - LIMIT_MARGIN_DEG:
            raise LookPlanError(f"{joint} {neck[joint]} is less than {LIMIT_MARGIN_DEG} deg inside its stop "
                                f"({lo:.2f} .. {hi:.2f}); the #273 margin")


def parse_case_name(name: str) -> tuple:
    """(set, design) from a case name as sim_render_part_cases.py makes it; a pool piece's design is "other"."""
    match = _CASE.match(name)
    if not match:
        raise LookPlanError(f"unknown case {name!r}")
    group, rest = match.groups()
    if group == "pool":
        return "pool", "other"
    return {"up": "upright"}.get(group, group), rest.split("_")[0]


def held_out_reason(name: str) -> Optional[str]:
    """Why this case is a held-out combination (config/disposition/split_v0.yaml, proposed), or None."""
    try:
        group, design = parse_case_name(name)
    except LookPlanError:
        return None
    if group in ("lying", "tilted") and design in ("111", "121"):
        return (f"PART{design} lying or rotated: ho_holed_block_lying in split_v0 (held-out; never rendered, so no "
                f"look at it)")
    if group == "occluded" and design in ("220", "221"):
        return (f"PART{design} under partial occlusion: ho_tall_cylinder_partial_occlusion in split_v0 (held-out; a "
                f"close look at it must not be rendered)")
    return None


def _number(value: float) -> str:
    text = f"{round(float(value), 2):.2f}".rstrip("0")
    return text + "0" if text.endswith(".") else text


def pose_key(neck: dict, arm: str) -> str:
    """The name of a pose's empty-board reference: the neck goal to 0.01 deg and the arm condition."""
    return (f"r{_number(neck['neck_roll'])}_p{_number(neck['neck_pitch'])}_y{_number(neck['neck_yaw'])}"
            f"_arm-{arm}")


def look_dirname(look: Look) -> str:
    return f"{look.case}@{look.id}"


def _look(entry: dict, known_cases) -> Look:
    if not isinstance(entry, dict):
        raise LookPlanError(f"a look must be an object, not {entry!r}")
    missing = [k for k in _LOOK_REQUIRED if k not in entry]
    where = entry.get("id", "?")
    extra = sorted(set(entry) - set(_LOOK_REQUIRED) - set(_LOOK_OPTIONAL))
    if extra:
        raise LookPlanError(f"look {where}: unexpected key {', '.join(extra)}")
    if missing:
        raise LookPlanError(f"look {where}: {', '.join(missing)} required (a look names its own neck pose and zooms)")
    if not isinstance(entry["id"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", entry["id"]):
        raise LookPlanError(f"a look's id must be letters, digits, '_', '.' or '-', not {entry['id']!r}")
    if entry["action"] not in ACTIONS:
        raise LookPlanError(f"look {where}: action must be one of {', '.join(ACTIONS)}, not {entry['action']!r}")
    held = held_out_reason(entry["case"])
    if held:
        raise LookPlanError(f"look {where}: held-out combination refused: {held}")
    if entry["case"] not in known_cases:
        raise LookPlanError(f"look {where}: unknown case {entry['case']!r}")
    check_pose(entry["neck"])
    zooms = entry["zooms"]
    if not isinstance(zooms, list) or not zooms or any(z not in ZOOMS for z in zooms) or len(set(zooms)) != len(zooms):
        raise LookPlanError(f"look {where}: zoom must be a non-empty list of {', '.join(ZOOMS)}, not {zooms!r}")
    return Look(entry["id"], entry["case"], entry["action"], {k: float(entry["neck"][k]) for k in NECK_JOINTS},
                tuple(zooms), entry.get("row"), entry.get("rule_id"), entry.get("previous"))


def load_plan(source, known_cases) -> Plan:
    """A plan from a path or a parsed document, checked in full. `known_cases`: the case names that are rendered."""
    if isinstance(source, (str, Path)):
        try:
            source = json.loads(Path(source).read_text())
        except (OSError, ValueError) as exc:
            raise LookPlanError(f"{source}: {exc}") from exc
    if not isinstance(source, dict) or set(source) != set(_PLAN_KEYS):
        raise LookPlanError(f"a plan has exactly the keys {', '.join(_PLAN_KEYS)}")
    if source["version"] != VERSION:
        raise LookPlanError(f"plan version must be {VERSION}, not {source['version']!r}")
    if source["arm"] not in ARM_CONDITIONS:
        raise LookPlanError(f"plan arm must be one of {', '.join(ARM_CONDITIONS)}, not {source['arm']!r}")
    if not isinstance(source["looks"], list) or not source["looks"]:
        raise LookPlanError("a plan needs at least one look")
    looks, seen = [], {}
    for entry in source["looks"]:
        look = _look(entry, known_cases)
        if look.id in seen:
            raise LookPlanError(f"look id {look.id} is listed twice")
        if look.previous is not None and (look.previous not in seen or seen[look.previous].case != look.case):
            raise LookPlanError(f"look {look.id}: previous {look.previous!r} must be an earlier look on the same case")
        seen[look.id] = look
        looks.append(look)
    sha = hashlib.sha256(json.dumps(source, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return Plan(source["version"], source["arm"], tuple(looks), sha)


def provenance(plan: Plan, look: Look, *, sim: dict, reached: dict, arm_deg: Optional[dict], render_time_utc: str,
               scene_sha256: str, sim_step: int, sim_time_s: float, reference: str,
               looks_table_sha256: Optional[str] = None) -> dict:
    """The record kept with one look (case.json "look", and looks.json): what chose it, what was commanded and read
    back, and which sim and scene made the frames."""
    return {"look": {"id": look.id, "action": look.action, "row": look.row, "rule_id": look.rule_id,
                     "previous": look.previous},
            "plan_version": plan.version, "plan_sha256": plan.sha256, "looks_table_sha256": looks_table_sha256,
            "case": look.case, "neck_goal_deg": dict(look.neck), "neck_readback_deg": dict(reached),
            "zooms": list(look.zooms), "arm_condition": plan.arm, "arm_deg": arm_deg, "empty_reference": reference,
            "sim": dict(sim), "scene_sha256": scene_sha256, "sim_step": sim_step, "sim_time_s": sim_time_s,
            "render_time_utc": render_time_utc}
