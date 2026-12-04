"""The look plan (S3, #130): explicit neck pose and zoom per case, the #273 margin, held-out refusal, provenance, and
the D5 arm-parked condition. Pure checks here; one offline render when the sim's Python is at hand."""
import copy
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from reachy_ai.reasoner import look_plan as lp

ROOT = Path(__file__).resolve().parents[1]
SIM = Path(os.environ.get("REACHY_SIM_REPO", Path.home() / "reachy-1-2-sim"))
SCRIPT = ROOT / "scripts" / "sim_render_part_cases.py"

NECK = {"neck_roll": 0.0, "neck_pitch": 62.0, "neck_yaw": -4.0}


def look(**changes):
    entry = {"id": "L1", "case": "up_110_r2c1", "action": "close", "row": "K10", "rule_id": "R10",
             "neck": dict(NECK), "zooms": ["OUT", "IN"]}
    entry.update(changes)
    return entry


def plan(*looks, **changes):
    doc = {"version": "look_plan_v0", "arm": "rest", "looks": list(looks) or [look()]}
    doc.update(changes)
    return doc


KNOWN = {"up_110_r2c1", "up_210_r3c3", "yaw_110_20", "lying_110_0", "occluded_110_0", "tilted_220_30"}


def load(doc, known=KNOWN):
    return lp.load_plan(copy.deepcopy(doc), known)


# --- the plan's shape ------------------------------------------------------------------------------------

def test_a_valid_plan_loads_with_its_hash():
    loaded = load(plan(look(), look(id="L2", action="reframe", previous="L1")))
    assert [l.id for l in loaded.looks] == ["L1", "L2"] and loaded.arm == "rest"
    assert len(loaded.sha256) == 64
    assert loaded.looks[0].neck == NECK and loaded.looks[0].zooms == ("OUT", "IN")
    assert load(plan()).sha256 == load(plan()).sha256


@pytest.mark.parametrize("change, message", [
    ({"action": "zoom_in"}, "action"),
    ({"neck": {"neck_pitch": 60.0}}, "neck"),
    ({"neck": {**NECK, "neck_pitch": float("nan")}}, "neck"),
    ({"zooms": []}, "zoom"), ({"zooms": ["INTER"]}, "zoom"),
    ({"case": "up_999_r1c1"}, "unknown case"),
    ({"extra": 1}, "unexpected"),
    ({"id": ""}, "id"),
])
def test_a_look_without_an_explicit_pose_zoom_or_known_case_is_refused(change, message):
    with pytest.raises(lp.LookPlanError, match=message):
        load(plan(look(**change)))


def test_every_look_needs_its_neck_and_zoom_spelled_out():
    entry = look()
    del entry["neck"]
    with pytest.raises(lp.LookPlanError, match="neck"):
        load(plan(entry))
    entry = look()
    del entry["zooms"]
    with pytest.raises(lp.LookPlanError, match="zoom"):
        load(plan(entry))


def test_ids_are_unique_and_a_previous_look_must_come_first_on_the_same_case():
    with pytest.raises(lp.LookPlanError, match="twice"):
        load(plan(look(), look()))
    with pytest.raises(lp.LookPlanError, match="previous"):
        load(plan(look(id="L2", previous="L1"), look()))
    with pytest.raises(lp.LookPlanError, match="previous"):
        load(plan(look(), look(id="L2", case="up_210_r3c3", previous="L1")))


def test_the_plan_version_and_arm_condition_are_checked():
    with pytest.raises(lp.LookPlanError, match="version"):
        load(plan(version="look_plan_v9"))
    with pytest.raises(lp.LookPlanError, match="arm"):
        load(plan(arm="raised"))
    assert load(plan(arm="parked_d5")).arm == "parked_d5"


# --- the #273 margin ---------------------------------------------------------------------------------------

def test_the_pitch_is_at_most_64_and_every_joint_is_07_inside_its_stop():
    lp.check_pose({"neck_roll": 0.0, "neck_pitch": 64.0, "neck_yaw": 0.0})
    for neck in ({"neck_roll": 0.0, "neck_pitch": 64.05, "neck_yaw": 0.0},
                 {"neck_roll": 0.0, "neck_pitch": -45.5, "neck_yaw": 0.0},
                 {"neck_roll": 45.5, "neck_pitch": 60.0, "neck_yaw": 0.0},
                 {"neck_roll": 0.0, "neck_pitch": 60.0, "neck_yaw": 159.5}):
        with pytest.raises(lp.LookPlanError, match="margin|pitch"):
            lp.check_pose(neck)
    with pytest.raises(lp.LookPlanError, match="pitch"):
        load(plan(look(neck={**NECK, "neck_pitch": 64.2})))


def test_the_margin_is_measured_from_the_mjcf_travel():
    assert lp.NECK_LIMITS_DEG["neck_pitch"] == pytest.approx((-45.84, 64.74), abs=0.01)
    lo, hi = lp.NECK_LIMITS_DEG["neck_yaw"]
    assert lo == pytest.approx(-159.85, abs=0.01) and hi == pytest.approx(159.85, abs=0.01)
    assert lp.LIMIT_MARGIN_DEG == 0.7 and lp.PITCH_MAX_DEG == 64.0


# --- held-out refusal --------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, held_out", [
    ("lying_111_0", True), ("lying_121_90", True), ("tilted_111_30", True),
    ("occluded_220_0", True), ("occluded_221_1", True),
    ("lying_110_0", False), ("occluded_110_0", False), ("occluded_111_0", False), ("up_220_r1c1", False),
    ("yaw_111_20", False), ("pool_soda_can_r2c2", False),
])
def test_held_out_combinations_are_named_by_the_case_name(name, held_out):
    assert (lp.held_out_reason(name) is not None) is held_out


def test_a_look_at_a_held_out_combination_is_refused_even_if_the_case_is_known():
    with pytest.raises(lp.LookPlanError, match="held-out"):
        load(plan(look(case="occluded_221_0")), known=KNOWN | {"occluded_221_0"})


def test_the_close_look_at_an_occluded_tall_cylinder_is_the_designs_own_example():
    reason = lp.held_out_reason("occluded_220_1")
    assert "PART220" in reason and "split_v0" in reason


# --- provenance and keys ------------------------------------------------------------------------------------

def test_a_look_gets_a_directory_name_and_a_reference_key_from_its_pose_and_arm():
    loaded = load(plan(look()))
    assert lp.look_dirname(loaded.looks[0]) == "up_110_r2c1@L1"
    key = lp.pose_key(NECK, "rest")
    assert key == "r0.0_p62.0_y-4.0_arm-rest"
    assert key != lp.pose_key(NECK, "parked_d5")
    assert lp.pose_key({**NECK, "neck_yaw": -4.04}, "rest") != key


def test_provenance_names_the_look_the_plan_and_the_sim():
    loaded = load(plan(look()))
    record = lp.provenance(loaded, loaded.looks[0], sim={"commit": "d9bafb0", "dirty": False, "mujoco": "3.11"},
                           reached={"neck_roll": 0.0, "neck_pitch": 61.99, "neck_yaw": -4.0}, arm_deg=None,
                           render_time_utc="2026-12-03T20:00:00Z", scene_sha256="ab" * 32, sim_step=1200,
                           sim_time_s=2.4, reference=lp.pose_key(NECK, "rest"))
    assert record["look"] == {"id": "L1", "action": "close", "row": "K10", "rule_id": "R10", "previous": None}
    assert record["plan_sha256"] == loaded.sha256 and record["plan_version"] == "look_plan_v0"
    assert record["neck_goal_deg"] == NECK and record["neck_readback_deg"]["neck_pitch"] == 61.99
    assert record["zooms"] == ["OUT", "IN"] and record["sim"]["commit"] == "d9bafb0"
    assert record["arm_condition"] == "rest" and record["empty_reference"] == "r0.0_p62.0_y-4.0_arm-rest"
    assert record["sim_step"] == 1200 and record["render_time_utc"].endswith("Z")
    json.dumps(record)


# --- the D5 arm-parked condition ------------------------------------------------------------------------------

def test_the_parked_pose_is_a_recorded_named_pose_inside_the_arms_travel():
    from reachy_ai.motion import arm_routes
    parked = lp.PARKED_ARM
    assert parked["name"] == "d5_parked_v0" and parked["condition"] == "parked_d5"
    assert set(parked["joints_deg"]) == set(arm_routes.ARM_JOINTS)
    for joint, value in parked["joints_deg"].items():
        lo, hi = arm_routes.ARM_LIMITS_DEG[joint]
        assert lo <= value <= hi, joint
    assert "D5" in parked["decision"] and "2026-12-03" in parked["decision"]


def test_the_parked_pose_is_never_a_look_target_of_a_held_out_case():
    # D5 is a development condition: the arm option changes nothing about which cases may be rendered
    with pytest.raises(lp.LookPlanError, match="held-out"):
        load(plan(look(case="lying_121_0"), arm="parked_d5"), known=KNOWN | {"lying_121_0"})


# --- the render script -----------------------------------------------------------------------------------------

def sim_python():
    for exe in (sys.executable, "python3"):
        try:
            done = subprocess.run([exe, "-c", "import mujoco, cv2"], capture_output=True)
        except OSError:
            continue
        if done.returncode == 0:
            return exe
    return None


def test_the_script_refuses_a_bad_plan_before_it_renders_anything(tmp_path):
    bad = tmp_path / "plan.json"
    bad.write_text(json.dumps(plan(look(neck={**NECK, "neck_pitch": 65.0}))))
    done = subprocess.run([sys.executable, str(SCRIPT), "--sim-repo", str(SIM), "--out", str(tmp_path / "o"),
                           "--look-plan", str(bad)], capture_output=True, text=True)
    assert done.returncode != 0 and "pitch" in done.stderr and not (tmp_path / "o").exists()


def test_the_script_refuses_a_held_out_case_before_it_renders_anything(tmp_path):
    bad = tmp_path / "plan.json"
    bad.write_text(json.dumps(plan(look(case="occluded_220_0"))))
    done = subprocess.run([sys.executable, str(SCRIPT), "--sim-repo", str(SIM), "--out", str(tmp_path / "o"),
                           "--look-plan", str(bad)], capture_output=True, text=True)
    assert done.returncode != 0 and "held-out" in done.stderr and not (tmp_path / "o").exists()


@pytest.mark.skipif(sim_python() is None or not SIM.exists(), reason="needs the sim's Python and checkout")
def test_one_look_renders_with_its_reference_and_provenance(tmp_path):
    entry = look(neck={"neck_roll": 0.0, "neck_pitch": 62.0, "neck_yaw": -4.0}, zooms=["OUT"])
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan(entry)))
    done = subprocess.run([sim_python(), str(SCRIPT), "--sim-repo", str(SIM), "--out", str(tmp_path / "o"),
                           "--look-plan", str(path), "--variants", "black"], capture_output=True, text=True,
                          timeout=600)
    assert done.returncode == 0, done.stderr[-2000:]
    folder = tmp_path / "o" / "black" / "up_110_r2c1@L1"
    assert (folder / "OUT_left.jpg").exists() and (folder / "OUT_right.jpg").exists()
    assert not (folder / "IN_left.jpg").exists()                    # only the zooms the plan names
    case = json.loads((folder / "case.json").read_text())
    assert case["look"]["look"]["id"] == "L1" and case["neck_deg"]["neck_pitch"] == pytest.approx(62.0, abs=2.0)   # the sim's neck settles 1 to 1.5 deg past a pitch goal
    key = case["look"]["empty_reference"]
    assert (tmp_path / "o" / "black" / f"_empty@{key}" / "OUT_left.jpg").exists()
    looks = json.loads((tmp_path / "o" / "looks.json").read_text())
    assert [l["look"]["id"] for l in looks["looks"]] == ["L1"]
