"""run_dev_trials --relooks active (S4, #131, sim #271): each re-look is served through looks_v0 and a look plan, the
passive ladder's look is taken where the table says none (D3), and the new figures are computed. Offline: the
re-look "renders" are copies of the fixture looks (plumbing, not geometry) made by a fake renderer that checks every
plan it is given with look_plan.load_plan, as the render script does."""
import importlib.util
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "scripts")]  # not tests/: the vosk model dir shadows vosk
import run_dev_trials as trials  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "_test_dev_trials_helpers", Path(__file__).resolve().parent / "test_dev_trials.py")
_helpers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_helpers)
POSES, lay_out, Stub = _helpers.POSES, _helpers.lay_out, _helpers.Stub

from reachy_ai.reasoner import active_looks as al  # noqa: E402
from reachy_ai.reasoner import look_plan as lp  # noqa: E402

CELL_TABLE = {f"r{r}c{c}": {"close": {"neck_roll": 0.0, "neck_pitch": 62.0, "neck_yaw": 3.0},
                            "reframe": {"neck_roll": 0.0, "neck_pitch": 62.0, "neck_yaw": 11.0}}
              for r in (1, 2, 3) for c in (1, 2, 3)}


class FakeRenderer:
    """What SimLookRenderer is to the sim: given a plan for a variant, writes <out>/<variant>/<case>@<id>/ (a copy of
    that case's first look) and the empty-board reference of each pose, with the provenance in case.json."""

    def __init__(self, cases: Path):
        self.cases, self.plans = cases, []

    def poses(self) -> dict:
        return CELL_TABLE

    def render(self, plan: dict, variant: str, out: Path) -> Path:
        known = {p.name for p in (self.cases / variant).iterdir() if not p.name.startswith("_")}
        loaded = lp.load_plan(plan, known)               # the render script's own check
        self.plans.append((variant, plan))
        for look in loaded.looks:
            key = lp.pose_key(look.neck, loaded.arm)
            dst = out / variant / lp.look_dirname(look)
            shutil.copytree(self.cases / variant / look.case, dst)
            data = json.loads((dst / "case.json").read_text())
            data["look"] = {"look": {"id": look.id, "action": look.action, "row": look.row, "rule_id": look.rule_id,
                                     "previous": look.previous}, "plan_sha256": loaded.sha256,
                            "neck_goal_deg": dict(look.neck), "arm_condition": loaded.arm, "empty_reference": key,
                            "sim": {"commit": "fake"}, "zooms": list(look.zooms)}
            (dst / "case.json").write_text(json.dumps(data))
            if not (out / variant / f"_empty@{key}").exists():
                shutil.copytree(self.cases / variant / "_empty", out / variant / f"_empty@{key}")
        return out


@pytest.fixture(scope="module")
def active(tmp_path_factory):
    cases = tmp_path_factory.mktemp("cases")
    lay_out(cases)
    passive = tmp_path_factory.mktemp("passive")
    for pose in POSES:
        lay_out(passive / pose)
    work = tmp_path_factory.mktemp("work")
    out = work / "run"
    renderer = FakeRenderer(cases)
    seen = {}
    real = trials.skip_entries

    def spy(entries):
        seen["entries"] = entries
        seen["skipped"], seen["cut"] = real(entries)
        return seen["skipped"], seen["cut"]

    patch = pytest.MonkeyPatch()
    patch.setattr(trials, "skip_entries", spy)
    argv = ["--cases", str(cases), "--relooks", "active", "--passive-relooks", str(passive), "--look-renders",
            str(work / "looks"), "--sim-repo", "unused", "--out", str(out), "--workers", "1", "--no-blur"]
    try:
        assert trials.main(argv, renderer=renderer) == 0
    finally:
        patch.undo()
    looks = {e["case_id"]: e for e in json.loads((out / "looks.json").read_text())}
    return SimpleNamespace(cases=cases, passive=passive, work=work, out=out, renderer=renderer, looks=looks,
                           summary=json.loads((out / "summary.json").read_text()), argv=argv, **seen)


def with_out(active, out: Path) -> list:
    i = active.argv.index("--out")
    return [*active.argv[:i], *active.argv[i + 2:], "--out", str(out)]


def test_a_stale_first_look_is_served_by_a_fresh_look_through_a_plan(active):
    stale = active.looks["black/up_221_r2c2/injected_stale_observation"]["looks"]
    served = stale[1]["served"]
    assert served["row"] == "K1" and served["action"] == "fresh" and served["source"] == "active_plan"
    prov = served["provenance"]
    assert prov["neck_goal_deg"] == al.BOARD_VIEW_NECK and prov["arm_condition"] == "rest"
    assert prov["plan_sha256"] and prov["empty_reference"]
    assert served["looks_table_sha256"] == active.summary["meta"]["active"]["looks_table"]["sha256"]
    plans = [plan for variant, plan in active.renderer.plans if variant == "black"]
    assert plans and all(p["arm"] == "rest" and p["version"] == lp.VERSION for p in plans)


def test_a_none_row_takes_the_passive_ladders_look_and_is_a_futile_look(active):
    lying = active.looks["black/lying_220_45"]["looks"]
    assert len(lying) >= 2
    served = lying[1]["served"]
    assert served["action"] == "none" and served["source"] == "passive_ladder" and served["row"] in ("K6", "K9")
    assert served["provenance"] is None and lying[1]["pose"] == lying[0]["relook_named"]["pose"]
    assert active.summary["active"]["futile"]["none_row_looks"] >= 1


def test_every_active_look_is_checked_against_the_look_plan_before_it_is_rendered(active):
    for _, plan in active.renderer.plans:
        lp.load_plan(plan, {look["case"] for look in plan["looks"]})
        assert all(look["zooms"] == ["OUT", "IN"] and look["row"] for look in plan["looks"])


def test_the_skip_counterfactual_refers_at_a_none_row_without_looking_again(active):
    skip = active.summary["active"]["skip"]
    assert skip["E"]["cases"] == active.summary["all"]["E"]["cases"]
    lying = active.summary["active"]["skip_cases"]["black/lying_220_45"]
    assert lying["looks"] == 1 and lying["final"]["disposition"] == "remeasure"
    assert lying["final"]["remeasure_route"] == "refer"


def test_the_new_figures_are_all_there_and_wrong_decisions_added_are_counted(active):
    figures = active.summary["active"]
    assert set(figures["vs_passive"]) >= {"referrals_converted", "converted_correct", "converted_wrong",
                                          "wrong_decisions_added", "committed_lost", "cases"}
    assert figures["vs_passive"]["wrong_decisions_added"] == 0
    per = figures["looks_per_case"]
    assert set(per) == {"active", "passive"} and sum(per["active"]["histogram"].values()) == per["active"]["cases"]
    assert figures["time_per_look"]["by_source"]["active_plan"]["looks"] >= 1
    assert figures["time_per_look"]["assumed"] == al.ASSUMED
    assert {"none_row_looks", "robot_body", "k4b_looks", "futile_total"} <= set(figures["futile"])


def test_the_passive_ladder_is_rerun_in_the_same_run_beside_the_active_one(active):
    assert (active.out / "decisions_passive.sqlite").exists() and (active.out / "decisions_skip.sqlite").exists()
    assert active.summary["active"]["passive"]["E"]["cases"] == active.summary["all"]["E"]["cases"]


def test_the_run_records_the_looks_table_the_plan_and_the_arm_condition(active):
    meta = active.summary["meta"]["active"]
    assert meta["looks_table"]["version"] == "looks_v0" and meta["arm_condition"] == "rest"
    assert meta["plan_sha256"] and meta["modelled_time_assumptions"] == al.ASSUMED


def test_only_f_may_run_as_an_ai_configuration_in_an_active_run(active, tmp_path):
    with pytest.raises(SystemExit, match="only F"):
        trials.main([*with_out(active, tmp_path / "x"), "--ai", "C", "--max-calls", "5"], renderer=active.renderer)


def test_f_active_is_served_through_the_look_table_and_recorded(active, tmp_path):
    stub = Stub("remeasure")
    out = tmp_path / "f"
    argv = with_out(active, out)
    argv[argv.index("--look-renders") + 1] = str(tmp_path / "looks")   # a fresh folder: renders are never overwritten
    assert trials.main([*argv, "--ai", "F", "--max-calls", "500"],
                       provider=stub, renderer=active.renderer) == 0
    looks = json.loads((out / "looks.json").read_text())
    assert stub.users and all("F" in e["decided_looks"] for e in looks)
    summary = json.loads((out / "summary.json").read_text())
    assert summary["meta"]["ai"]["configurations"] == ["F"] and summary["meta"]["active"]["arm_condition"] == "rest"


def test_the_second_d5_condition_is_a_named_pose_inside_the_arms_travel():
    from reachy_ai.motion import arm_routes
    v1 = lp.PARKED_ARMS["parked_d5_v1"]
    assert v1["name"] == "d5_parked_v1" and "parked_d5_v1" in lp.ARM_CONDITIONS
    assert set(v1["joints_deg"]) == set(arm_routes.ARM_JOINTS) and v1["joints_deg"] != lp.PARKED_ARM["joints_deg"]
    for joint, value in v1["joints_deg"].items():
        lo, hi = arm_routes.ARM_LIMITS_DEG[joint]
        assert lo <= value <= hi, joint


def test_active_needs_the_passive_renders_and_a_renderer(active, tmp_path):
    base = ["--cases", str(active.cases), "--relooks", "active", "--out", str(tmp_path / "y"), "--workers", "1"]
    with pytest.raises(SystemExit, match="--passive-relooks"):
        trials.main(base, renderer=active.renderer)
    with pytest.raises(SystemExit, match="--sim-repo"):
        trials.main([*base, "--passive-relooks", str(active.passive), "--look-renders", str(tmp_path / "z")])


def test_the_arm_condition_of_the_first_looks_must_match_the_run(active, tmp_path):
    with pytest.raises(SystemExit, match="parked"):
        trials.main([*with_out(active, tmp_path / "parked"), "--arm-parked"], renderer=active.renderer)


def test_the_modelled_time_of_each_look_follows_the_head_gate(active):
    lying = active.looks["black/lying_220_45"]["looks"]
    first, second = lying[0], lying[1]
    assert first["modelled_s"] is None                                       # the first look is the baseline
    assert second["modelled_s"]["total_s"] > 0 and second["modelled_s"]["move_s"] >= 0
    stale = active.looks["black/up_221_r2c2/injected_stale_observation"]["looks"][1]
    assert stale["modelled_s"]["move_s"] == 0.0                              # fresh: the same pose


def test_the_skip_counterfactual_leaves_a_case_without_a_none_row_unchanged(active):
    """D3: only a case whose table row said none changes; the others are the same entries."""
    assert active.cut and len(active.skipped) == len(active.entries)
    for before, after in zip(active.entries, active.skipped):
        if before.case_id in active.cut:
            assert len(after.looks) == active.cut[before.case_id]["looks"] < len(before.looks)
            assert after.decisions["E"][-1].remeasure_route == "refer"
            assert before.decisions["E"][-1].remeasure_route != "reobserve" or len(before.looks) > 1
        else:
            assert after is before


def test_a_decision_replaced_by_a_referral_is_still_a_valid_decision(active):
    for entry in active.skipped:
        if entry.case_id in active.cut:
            final = entry.decisions["E"][-1]
            assert final.disposition == "remeasure" and type(final).from_dict(final.to_dict()) == final


def test_a_pool_variants_plan_is_rendered_with_the_pool_cases_known(tmp_path, monkeypatch):
    seen = []
    renderer = trials.SimLookRenderer(tmp_path, "python3", "rest")
    monkeypatch.setattr(renderer, "_run", lambda *args: seen.append(args) or "")
    renderer.render({"version": lp.VERSION, "arm": "rest", "looks": []}, "pool_black", tmp_path / "o")
    renderer.render({"version": lp.VERSION, "arm": "rest", "looks": []}, "black", tmp_path / "o")
    assert "--pool" in seen[0] and "--pool" not in seen[1]
