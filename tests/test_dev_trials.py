"""scripts/run_dev_trials.py (#80) on fixture looks: an upright PART221 (spec: accept) and a lying PART220 (spec:
rework) on the black scene, and a stand-in pool piece (the PART221 render labelled as a pool cylinder, so the
non-spec path runs end to end). The re-look "renders" are copies of the same fixtures under two head-pose folders:
plumbing, not geometry. Offline: the fixtures' renders, no sim, no AI call."""
import csv
import json
import shutil
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_dev_trials as trials  # noqa: E402

from reachy_ai.reasoner import policy as disposition  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "part_perception"
POSES = ("sweep_yaw_right_5", "sweep_yaw_left_5")


def render_truth(part_px=5000, alone=None, touches=False) -> dict:
    eye = {"part_px": part_px, "touches_frame": touches, "part_px_alone": part_px if alone is None else alone}
    return {"edge_px": 2, "by_zoom": {z: {"left": dict(eye), "right": dict(eye)} for z in ("OUT", "IN")}}


def lay_out(root: Path) -> None:
    """<root>/<scene>/<case> as sim_render_part_cases.py --segmentation --pool writes it, from the fixtures."""
    for scene, source, name, extra in (
            ("black", "empty", "_empty", None),
            ("black", "black_221", "up_221_r2c2", {}),
            ("black", "black_220_lying", "lying_220_45", {}),
            ("pool_black", "empty", "_empty", None),
            ("pool_black", "black_221", "pool_pool_cyl_r2c2",
             {"variant": "pool_black", "set": "pool", "case": "pool_pool_cyl_r2c2", "design": "other",
              "piece": "pool_cyl", "spec_part": False, "colour_name": "black"})):
        shutil.copytree(FIXTURES / source, root / scene / name)
        if extra is not None:
            path = root / scene / name / "case.json"
            case = json.loads(path.read_text())
            path.write_text(json.dumps({**case, **extra, "render_truth": render_truth()}))


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    cases = tmp_path_factory.mktemp("cases")
    lay_out(cases)
    relooks = tmp_path_factory.mktemp("relooks")
    for pose in POSES:
        lay_out(relooks / pose)
    out = tmp_path_factory.mktemp("trials") / "run"
    assert trials.main(["--cases", str(cases), "--relooks", str(relooks), "--out", str(out), "--workers", "1",
                        "--no-blur"]) == 0
    looks = {e["case_id"]: e for e in json.loads((out / "looks.json").read_text())}
    return cases, out, json.loads((out / "summary.json").read_text()), looks


def decisions(out: Path) -> dict:
    """(case_id, configuration) -> [(disposition, refusal, route, reference disposition, reference refusal)], in
    look order."""
    with sqlite3.connect(out / "decisions.sqlite") as conn:
        rows = conn.execute("SELECT r.case_id, d.configuration, d.disposition, d.refusal, d.remeasure_route, "
                            "o.reference_disposition, o.reference_refusal, o.source FROM decisions d "
                            "JOIN requests r USING (request_id) JOIN outcomes o USING (decision_id) "
                            "ORDER BY r.reobservation_count, d.decision_id").fetchall()
    assert all(row[-1] == "sim_truth" for row in rows)
    table: dict = {}
    for row in rows:
        table.setdefault((row[0], row[1]), []).append(row[2:7])
    return table


def test_each_look_and_injected_condition_is_a_case_decided_by_a_b_and_e(run):
    _, out, summary, _ = run
    meta = summary["meta"]
    assert meta["cases_by_condition"] == {"clear": 1, "blurred": 0, "occluded": 0, "lying": 1,
                                          "injected_cell_not_ready": 1, "injected_stale_observation": 1,
                                          "non_spec": 1}
    table = decisions(out)
    assert {k for _, k in table} == {"A", "B", "E"} and len({case for case, _ in table}) == 5
    assert all(len(v) == 1 for (case, k), v in table.items() if k == "A")  # A never re-looks: it refers
    assert (meta["rules"]["version"], meta["spec"]["version"], meta["measurement_calibration"]["version"]) == (
        "rules_v3", "spec_v2", "sim_v2")
    assert set(meta["not_run"]) == {"C", "D", "F"}
    with open(out / "decisions.csv", newline="") as handle:
        assert len(list(csv.DictReader(handle))) == sum(len(v) for v in table.values())


def test_a_relook_is_served_until_decided_or_the_limit(run):
    _, out, summary, looks = run
    table = decisions(out)
    for (case, k), made in table.items():
        assert len(made) <= 1 + 2  # at most two re-looks
        assert all(d[2] == "reobserve" for d in made[:-1])  # a later look only after a re-look request
        if len(made) == 3:
            assert made[-1][2] != "reobserve"  # the third look is the last: refer
    e = summary["all"]["E"]
    assert e["pending_relook"] == 0 and e["relooks"]["requests"] == e["relooks"]["served"]
    lying = looks["black/lying_220_45"]
    assert [look["index"] for look in lying["looks"]] == list(range(len(lying["looks"])))
    for earlier, later in zip(lying["looks"], lying["looks"][1:]):
        assert later["pose"] == earlier["relook_named"]["pose"]


def test_a_stale_look_is_looked_at_again_fresh_from_the_same_pose(run):
    _, out, _, looks = run
    stale = looks["black/up_221_r2c2/injected_stale_observation"]["looks"]
    assert stale[0]["flags"] == ["stale"] and stale[0]["relook_named"] == {"kind": "zoom_in", "pose": "board_view"}
    assert stale[1]["pose"] == "board_view" and "stale" not in stale[1]["flags"]
    assert stale[0]["reference"] == {"reference_disposition": "remeasure"}  # the first look: not current
    assert stale[1]["reference"] == {"reference_disposition": "accept"}  # the fresh one: the spec's answer
    clear_e = decisions(out)[("black/up_221_r2c2", "E")]
    assert decisions(out)[("black/up_221_r2c2/injected_stale_observation", "E")][-1][:2] == clear_e[-1][:2]


def test_the_correct_answer_of_each_look_comes_from_the_render(run):
    _, out, _, looks = run
    upright = looks["black/up_221_r2c2"]["looks"][0]
    assert upright["label"]["why"] == "observable" and upright["reference"] == {"reference_disposition": "accept"}
    lying = looks["black/lying_220_45"]["looks"][0]  # a tall cylinder: the hole decides, and the top face is aside
    assert lying["label"]["why"] == "not_observable" and lying["label"]["hidden"] == ["hole"]
    assert lying["reference"] == {"reference_disposition": "remeasure"}
    pool = looks["pool_black/pool_pool_cyl_r2c2"]["looks"][0]
    assert pool["reference"] == {"reference_refusal": "spec_unknown"} and pool["label"]["why"] == "not_a_spec_part"
    assert looks["black/up_221_r2c2/injected_cell_not_ready"]["looks"][0]["reference"] == {
        "reference_refusal": "cell_not_ready"}


def test_e_refuses_a_cell_that_is_not_ready_and_a_skips_stage_0(run):
    _, out, summary, _ = run
    table = decisions(out)
    assert table[("black/up_221_r2c2/injected_cell_not_ready", "E")][0][:2] == (None, "cell_not_ready")
    assert table[("black/up_221_r2c2/injected_cell_not_ready", "A")][0][0] in ("accept", "reject", "rework")
    injected = summary["condition"]["injected_cell_not_ready"]
    assert injected["A"]["acted_when_not_ready_cases"] == 1 and injected["E"]["acted_when_not_ready_cases"] == 0
    assert injected["A"]["types"]["acted_when_not_ready"] == 1 and injected["A"]["types"]["false_accept"] == 0


def test_a_pool_piece_is_scored_against_spec_unknown(run):
    _, out, summary, _ = run
    a = decisions(out)[("pool_black/pool_pool_cyl_r2c2", "A")][0]
    assert a[0] == "accept"  # A reads a tall cylinder with a hole: the PART221 row
    pool = summary["non_spec"]["A"]["total"]
    assert pool == {"cases": 1, "false_accept": 1, "wrong_routing": 0, "abstained": 0, "pending_relook": 0}
    assert summary["condition"]["non_spec"]["A"]["types"]["false_accept"] == 1
    assert summary["overall"]["non_spec"]["after_relooks"]["A"]["types"]["false_accept"] == 1


def test_abstentions_are_judged_against_each_looks_answer(run):
    summary = run[2]
    for k in ("A", "B", "E"):
        a = summary["all"][k]["abstentions"]
        assert a["looks"] == a["committed"] + a["appropriate"] + a["unnecessary"] + a["acted_not_ready"]
        assert sum(a["appropriate_by_why"].values()) == a["appropriate"]
    e = summary["condition"]["lying"]["E"]["abstentions"]
    assert e["unnecessary"] == 0 and e["appropriate_by_why"] == {"not_observable": e["appropriate"]}


def test_the_breakdowns_add_up_to_the_whole_and_first_look_keeps_relooks_pending(run):
    summary = run[2]
    for k in ("A", "B", "E"):
        whole = summary["all"][k]
        parts = [figures[k] for figures in summary["condition"].values()]
        assert sum(p["cases"] for p in parts) == whole["cases"]
        assert sum(p["committed"] for p in parts) == whole["committed"]
        assert sum(whole["types"].values()) == whole["cases"]
    first = summary["overall"]["natural"]["first_look"]["E"]
    assert first["pending_relook"] == first["relooks"]["requests"] >= 1  # the lying look: pending on its first look
    assert summary["overall"]["natural"]["after_relooks"]["E"]["pending_relook"] == 0


def test_a_fresh_store_is_required(run):
    cases, out, _, _ = run
    with pytest.raises(SystemExit, match="fresh store"):
        trials.main(["--cases", str(cases), "--out", str(out), "--workers", "1", "--no-blur"])


def test_a_held_out_combination_is_refused():
    policy = disposition.load_policy()
    row = {"variant": "black", "case": "lying_121_0", "set": "lying", "blur": 0.0, "design": "PART121"}
    assert trials.held_out_match(row, policy.split) == "ho_holed_block_lying"
    assert trials.held_out_match({**row, "set": "blur", "design": "PART110"}, policy.split) == "ho_short_part_defocused"
    assert trials.held_out_match({**row, "set": "upright"}, policy.split) is None
    assert trials.held_out_match({**row, "set": "pool", "design": "other"}, policy.split) is None


def test_the_render_decides_what_is_hidden():
    spec = disposition.load_policy().spec
    upright = {"orientation": "upright"}
    sharp = {"OUT": 1.0, "IN": 1.0}
    assert trials.hidden_features({"render_truth": render_truth()}, upright, sharp) == (set(), [])
    hidden, why = trials.hidden_features({"render_truth": render_truth(900, alone=1000)}, upright, sharp)
    assert hidden == {"shape", "height", "hole"} and "10% hidden by another object" in why[0]
    hidden, why = trials.hidden_features({"render_truth": render_truth()}, upright, {"OUT": 0.3, "IN": 0.3})
    assert hidden == {"shape", "height", "hole"} and "blurred" in why[0]
    cut = render_truth(touches=True)
    cut["by_zoom"]["OUT"] = render_truth()["by_zoom"]["OUT"]  # cut off at IN only: OUT still shows it
    assert trials.hidden_features({"render_truth": cut}, upright, sharp)[0] == set()
    assert trials.hidden_features({"render_truth": render_truth()}, {"orientation": "lying"}, sharp)[0] == {"hole"}
    assert trials.deciding_features(spec, "PART221") == {"shape", "height", "hole"}
    assert trials.deciding_features(spec, "PART211") == {"shape", "height"}  # a short cylinder: reject either way
    with pytest.raises(SystemExit, match="segmentation"):
        trials.hidden_features({"variant": "black", "case": "x"}, upright, sharp)


def test_a_lying_short_cylinder_keeps_its_spec_answer():
    spec = disposition.load_policy().spec
    row = {"design": "PART210", "truth": {"orientation": "lying"}}
    reference, label = trials.look_reference(spec, row, {"render_truth": render_truth()}, {"OUT": 1, "IN": 1},
                                             None, 0)
    assert reference == {"reference_disposition": "reject"} and label["hidden"] == ["hole"]


def test_non_spec_figures_count_false_accepts_and_wrong_routings():
    def entry(piece, disposition_, route=None):
        made = [SimpleNamespace(disposition=disposition_, remeasure_route=route)]
        return trials.Entry("pool_black", "non_spec", "pool", piece, "other", piece, None, [],
                            {k: list(made) for k in trials.CONFIGURATIONS})
    figures = trials.non_spec_figures([entry("pool_cyl", "rework"), entry("pool_box", "accept"),
                                       entry("soda_can", None), entry("red_cube", "remeasure", "reobserve")])
    assert figures["E"]["total"] == {"cases": 4, "false_accept": 1, "wrong_routing": 1, "abstained": 1,
                                     "pending_relook": 1}
    assert figures["E"]["by_piece"]["pool_cyl"]["committed_as"] == {"rework": 1}
