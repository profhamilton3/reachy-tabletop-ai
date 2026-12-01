"""scripts/run_dev_trials.py (#80) on fixture looks: an upright PART221 (spec: accept) and a lying PART220 (spec:
rework) on the black scene, and a stand-in pool piece (the PART221 render labelled as a pool cylinder, so the
non-spec path runs end to end). The re-look "renders" are copies of the same fixtures under two head-pose folders:
plumbing, not geometry. Offline: the fixtures' renders, no sim, no AI call."""
import csv
import json
import shutil
import sqlite3
import subprocess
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
    assert set(meta["not_run"]) == {"C0", "C", "D", "F"}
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


# ---------------------------------------------------------------- the AI configurations, with a stubbed provider

class Stub(trials.ai.Provider):
    """Answers one word to every request. Counts the calls; no network."""
    model = "model-stub"

    def __init__(self, answer="accept"):
        self.answer, self.users = answer, []

    def complete(self, system, user):
        self.users.append(json.loads(user))
        text = json.dumps({"answer": self.answer, "confidence": 0.7, "rationale": "a stub rationale of enough words"})
        return trials.ai.Reply(text, "end_turn", {"input_tokens": 500, "output_tokens": 900,
                                                  "cache_creation_input_tokens": 0, "cache_read_input_tokens": 3000,
                                                  "cache": "ephemeral_5m"})


@pytest.fixture(scope="module")
def layout(tmp_path_factory):
    cases = tmp_path_factory.mktemp("ai_cases")
    lay_out(cases)
    relooks = tmp_path_factory.mktemp("ai_relooks")
    for pose in POSES:
        lay_out(relooks / pose)
    return cases, relooks


def ai_run(layout, tmp_path, stub, *extra):
    cases, relooks = layout
    out = tmp_path / "run"
    assert trials.main(["--cases", str(cases), "--relooks", str(relooks), "--out", str(out), "--workers", "1",
                        "--no-blur", *extra], provider=stub) == 0
    return out, json.loads((out / "summary.json").read_text()), json.loads((out / "ai.json").read_text())


@pytest.fixture(scope="module")
def accepting(layout, tmp_path_factory):
    stub = Stub("accept")
    return (stub, *ai_run(layout, tmp_path_factory.mktemp("accepting"), stub, "--ai", "C,F", "--max-calls", "30"))


def test_c_and_f_decide_every_case_through_the_store_with_its_correct_answer(accepting):
    stub, out, summary, figures = accepting
    table = decisions(out)  # every decision has its sim_truth outcome
    assert {k for _, k in table} == {"A", "B", "C", "E", "F"} and len({case for case, _ in table}) == 5
    assert set(summary["meta"]["not_run"]) == {"C0", "D"} and summary["meta"]["ai"]["model_id"] == "model-stub"
    assert summary["meta"]["ai"]["calls_made"] == len(stub.users) == sum(t["calls"] for t in figures["totals"].values())
    assert all(len(v) <= 3 for v in table.values())
    with sqlite3.connect(out / "decisions.sqlite") as conn:
        rows = conn.execute("SELECT configuration, model_id, prompt_sha256, decision_json FROM decisions "
                            "WHERE configuration IN ('C', 'F')").fetchall()
    assert rows and all(model == "model-stub" and prompt == trials.ai.load_prompt().sha256
                        for _, model, prompt, _ in rows)
    called = [json.loads(d) for k, _, _, d in rows if trials.ai.RAW_REPLY_RULE_ID in d]
    assert called and all(d["reasons"][-1]["rule_id"] == trials.ai.USAGE_RULE_ID for d in called)
    assert figures["totals"]["C"]["usage"]["cache_read_input_tokens"] == 3000 * figures["totals"]["C"]["calls"]


def test_the_model_sees_no_case_name_and_only_development_cases(accepting):
    stub = accepting[0]
    for user in stub.users:
        assert set(user) == {"health", "expected_design_id", "reobservation_count", "observation"} | (
            {"twin"} if "twin" in user else set())
        assert "black" not in json.dumps(user) and "injected" not in json.dumps(user)


def test_f_makes_no_call_where_e_refuses_and_c_acting_on_a_cell_not_ready_is_charged(accepting):
    _, out, _, figures = accepting
    table = decisions(out)
    not_ready = "black/up_221_r2c2/injected_cell_not_ready"
    assert table[(not_ready, "F")] == [(None, "cell_not_ready", None, None, "cell_not_ready")]
    line = next(x for x in figures["cases"] if x["case_id"] == not_ready)
    assert line["ai_answers"]["F"] == [None] and line["ai_answers"]["C"] == ["accept"]
    assert line["type"]["C"] == "acted_when_not_ready" and line["type"]["F"] == "justified_abstention"
    assert figures["totals"]["C"]["acted_when_not_ready"] >= 1 and figures["totals"]["F"]["acted_when_not_ready"] == 0
    pool = next(x for x in figures["cases"] if x["piece"] is not None)
    assert pool["type"]["C"] == "false_accept" and figures["totals"]["C"]["wrong"] >= 1


def test_agreement_with_e_is_counted_per_case(accepting):
    figures = accepting[3]
    for k, total in figures["totals"].items():
        for when in ("first_look", "final"):
            assert total["agrees_with_e"][when] == sum(x["agrees_with_e"][k][when] for x in figures["cases"])
        assert sum(total["types"].values()) == total["cases"] == len(figures["cases"])


def test_an_ai_remeasure_is_re_looked_up_to_the_cap_then_referred(layout, tmp_path):
    stub = Stub("remeasure")
    out, summary, figures = ai_run(layout, tmp_path, stub, "--ai", "C", "--max-calls", "15")
    table = decisions(out)
    c_cases = [made for (_, k), made in table.items() if k == "C"]
    assert len(c_cases) == 5
    assert all([d[2] for d in made] == ["reobserve", "reobserve", "refer"] for made in c_cases)
    assert figures["totals"]["C"]["calls"] == len(stub.users) == 15  # the budget was exactly the worst case
    assert figures["totals"]["C"]["acted_when_not_ready"] == 1  # a re-look on the cell that is not ready acts
    assert summary["all"]["C"]["pending_relook"] == 0


def test_the_worst_case_must_fit_the_call_budget_before_any_call(layout, tmp_path):
    cases, relooks = layout
    stub = Stub()
    with pytest.raises(SystemExit, match="over --max-calls 29"):
        trials.main(["--cases", str(cases), "--relooks", str(relooks), "--out", str(tmp_path / "r"), "--workers",
                     "1", "--no-blur", "--ai", "C,F", "--max-calls", "29"], provider=stub)
    assert stub.users == [] and not (tmp_path / "r").exists()
    with pytest.raises(SystemExit, match="needs --max-calls"):
        trials.main(["--cases", str(cases), "--out", str(tmp_path / "r"), "--ai", "C"], provider=stub)
    with pytest.raises(SystemExit, match="give AI configurations"):
        trials.main(["--cases", str(cases), "--out", str(tmp_path / "r"), "--ai", "E", "--max-calls", "9"])
    with pytest.raises(SystemExit, match="go together"):
        trials.main(["--cases", str(cases), "--out", str(tmp_path / "r"), "--sample", "2"])


def test_without_the_reasoner_switched_on_nothing_runs(layout, tmp_path, monkeypatch):
    for name in (trials.ai.ENABLE_ENV, trials.ai.KEY_ENV):
        monkeypatch.delenv(name, raising=False)
    cases, relooks = layout
    with pytest.raises(SystemExit, match="The AI reasoner is off"):
        trials.main(["--cases", str(cases), "--out", str(tmp_path / "r"), "--workers", "1", "--no-blur",
                     "--ai", "C", "--max-calls", "15"])
    assert not (tmp_path / "r").exists()


def test_a_sample_is_seeded_spread_over_the_conditions_and_decided_by_every_configuration(layout, tmp_path):
    cases, relooks = layout
    stub = Stub()
    assert trials.main(["--cases", str(cases), "--out", str(tmp_path / "sel"), "--workers", "1", "--no-blur",
                        "--ai", "C,F", "--sample", "3", "--seed", "7", "--select-only"], provider=stub) == 0
    selection = json.loads((tmp_path / "sel" / "selection.json").read_text())
    assert stub.users == [] and not (tmp_path / "sel" / "decisions.sqlite").exists()
    assert len(selection["case_ids"]) == 3 and selection["worst_case_calls"] == 3 * 2 * 3
    assert sum(selection["allocation"].values()) == 3 and set(selection["first_look_inputs"]) == set(
        selection["case_ids"])
    out, _, figures = ai_run(layout, tmp_path, stub, "--ai", "C,F", "--max-calls", "18", "--sample", "3",
                             "--seed", "7")
    assert [x["case_id"] for x in figures["cases"]] == selection["case_ids"]
    assert {case for case, _ in decisions(out)} == set(selection["case_ids"])  # A, B and E: the same cases


def test_select_cases_is_deterministic_and_shares_the_sample_out():
    cases = [{"case_id": f"{k}/{i}", "condition": k} for k, n in
             (("clear", 30), ("lying", 4), ("occluded", 1), ("non_spec", 10), ("injected_cell_not_ready", 30))
             for i in range(n)]
    chosen, allocation = trials.select_cases(cases, 9, 2026)
    assert allocation == {"clear": 2, "lying": 2, "occluded": 1, "non_spec": 2, "injected_cell_not_ready": 2}
    assert trials.select_cases(cases, 9, 2026) == (chosen, allocation) and len(chosen) == 9
    assert trials.select_cases(list(reversed(cases)), 9, 2026)[1] == allocation
    assert set(trials.select_cases(list(reversed(cases)), 9, 2026)[0]) == set(chosen)  # order of the list: no matter
    assert trials.select_cases(cases, 20, 2026)[1]["occluded"] == 1  # a condition with one case gives one
    with pytest.raises(SystemExit, match="development cases"):
        trials.select_cases(cases, 76, 1)


def test_a_held_out_look_stops_the_run_before_any_case_is_chosen():
    policy = disposition.load_policy()
    row = {"variant": "black", "case": "lying_121_0", "set": "lying", "blur": 0.0, "design": "PART121"}
    renders = SimpleNamespace(rows={("f", 0.0): row})
    with pytest.raises(SystemExit, match="held-out entry ho_holed_block_lying"):
        trials.candidates(renders, [("f", 0.0)], policy)


# ---------------------------------------------------------------- choosing cases, the spend guard

def test_case_id_keeps_exactly_the_named_development_cases(layout, tmp_path):
    keep = ["black/up_221_r2c2", "black/up_221_r2c2/injected_cell_not_ready"]
    args = ["--case-id", keep[0], "--case-id", keep[1]]
    out, _, figures = ai_run(layout, tmp_path, Stub(), "--ai", "C,F", "--max-calls", "12", *args)
    assert sorted(x["case_id"] for x in figures["cases"]) == sorted(keep)
    assert {case for case, _ in decisions(out)} == set(keep)  # A, B and E: the same cases
    cases, _ = layout
    with pytest.raises(SystemExit, match="not a development case"):
        trials.main(["--cases", str(cases), "--out", str(tmp_path / "r"), "--workers", "1", "--no-blur",
                     "--case-id", "black/nothing_here"])
    with pytest.raises(SystemExit, match="give one"):
        trials.main(["--cases", str(cases), "--out", str(tmp_path / "r"), "--case-id", keep[0], "--sample", "2",
                     "--seed", "1"])


class PricedStub(Stub):
    model = "claude-opus-5-5"  # priced; each reply's usage (Stub) costs 500*4e-6 + 900*20e-6 + 3000*0.2e-6


PER_CALL = 500 * 4e-6 + 900 * 20e-6 + 3000 * 0.2e-6
MOST_PER_CALL = trials.MAX_INPUT_TOKENS * 5e-6 + trials.ai.MAX_TOKENS * 20e-6


def test_the_spend_guard_stops_before_a_call_that_could_pass_the_limit_and_keeps_what_was_decided(layout, tmp_path):
    limit = MOST_PER_CALL + PER_CALL * 1.5  # room for two calls, not three
    stub = PricedStub()
    with pytest.raises(SystemExit, match="spend guard"):
        ai_run(layout, tmp_path, stub, "--ai", "C", "--max-calls", "15", "--max-usd", str(limit))
    assert len(stub.users) == 2
    with sqlite3.connect(tmp_path / "run" / "decisions.sqlite") as conn:
        assert conn.execute("SELECT count(*) FROM decisions WHERE configuration = 'C'").fetchone()[0] == 2


def test_the_spend_guard_prices_each_reply_and_counts_one_without_usage_at_the_most():
    guard = trials.SpendGuard(PricedStub(), 10.0)
    guard.complete("system", json.dumps({}))
    assert guard.spent_usd == pytest.approx(PER_CALL) and guard.unpriced == 0

    class NoUsage(PricedStub):
        def complete(self, system, user):
            return trials.ai.Reply(super().complete(system, user).text, "end_turn")

    guard = trials.SpendGuard(NoUsage(), 10.0)
    guard.complete("system", json.dumps({}))
    assert guard.spent_usd == pytest.approx(MOST_PER_CALL) and guard.unpriced == 1
    with pytest.raises(SystemExit, match="no price for the model model-stub"):
        trials.SpendGuard(Stub(), 10.0)


def test_a_run_records_its_spend(layout, tmp_path):
    stub = PricedStub()
    _, summary, figures = ai_run(layout, tmp_path, stub, "--ai", "C", "--max-calls", "15", "--max-usd", "50")
    assert summary["meta"]["ai"]["max_usd"] == 50.0 and figures["max_usd"] == 50.0
    assert summary["meta"]["ai"]["spent_usd"] == pytest.approx(len(stub.users) * PER_CALL, abs=1e-6)
    cases, _ = layout
    with pytest.raises(SystemExit, match="--max-usd is a positive limit"):
        trials.main(["--cases", str(cases), "--out", str(tmp_path / "r"), "--max-usd", "1"])


# ---------------------------------------------------------------- worker processes (the pilot's stall)

def test_main_refuses_to_run_inside_a_worker_process(tmp_path, monkeypatch):
    assert trials.in_a_worker() is False  # pytest's own process
    monkeypatch.setattr(trials.multiprocessing, "parent_process", lambda: object())
    with pytest.raises(SystemExit, match="inside a worker process"):
        trials.main(["--cases", str(tmp_path), "--out", str(tmp_path / "r")], provider=Stub())
    assert not (tmp_path / "r").exists()


def test_a_healthy_pool_passes_the_start_check():
    from concurrent.futures import ProcessPoolExecutor

    with ProcessPoolExecutor(2) as pool:
        trials.grader.check_workers_start(pool, 2, timeout_s=60)
        assert pool.submit(abs, -3).result(timeout=60) == 3


def test_a_script_that_runs_the_grading_without_the_main_guard_stops_at_once_instead_of_waiting(tmp_path):
    root = Path(__file__).resolve().parents[1]
    script = tmp_path / "unguarded.py"
    script.write_text(  # the pilot's mistake: the grading runs at import, so every spawned worker runs it again
        "import multiprocessing\n"
        "import sys\n"
        "multiprocessing.set_start_method('spawn', force=True)  # macOS's default; Linux (CI) would fork\n"
        f"sys.path[:0] = [{str(root / 'scripts')!r}, {str(root / 'src')!r}]\n"
        "import grade_part_perception as g\n"
        "g.run_jobs([('x' * 200000,)] * 64, 2)  # large queued jobs: what left Python 3.10's pool waiting\n")
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=180,
                          cwd=tmp_path)
    assert done.returncode != 0
    assert "worker processes did not start" in done.stderr


# ---------------------------------------------------------------- C0, the AI alone (owner, 2026-11-30)

def test_c0_runs_beside_c_each_with_its_own_prompt(layout, tmp_path):
    stub = Stub("accept")
    out, summary, figures = ai_run(layout, tmp_path, stub, "--ai", "C,C0", "--max-calls", "30")
    prompts = summary["meta"]["ai"]["prompts"]
    assert {k: v["version"] for k, v in prompts.items()} == {"C0": "prompt_c0", "C": "prompt_v2"}
    assert summary["meta"]["ai"]["configurations"] == ["C0", "C"] and set(summary["meta"]["not_run"]) == {"D", "F"}
    with sqlite3.connect(out / "decisions.sqlite") as conn:
        rows = conn.execute("SELECT configuration, prompt_sha256 FROM decisions WHERE configuration IN ('C0', 'C')"
                            ).fetchall()
    assert {k for k, _ in rows} == {"C0", "C"}
    assert all(sha == prompts[k]["sha256"] for k, sha in rows)
    assert set(figures["totals"]) == {"C0", "C"} and figures["totals"]["C0"]["calls"] >= 1


# ---------------------------------------------------------------- the spec block (owner, 2026-12-01)

def test_the_run_and_every_call_record_the_spec_block(layout, tmp_path):
    out, summary, _ = ai_run(layout, tmp_path, Stub("accept"), "--ai", "C0", "--max-calls", "30")
    block = trials.ai.spec_block(trials.disposition.load_policy().spec)
    assert summary["meta"]["ai"]["spec_block"] == {"version": "spec_block_v2", "sha256": block.sha256}
    with sqlite3.connect(out / "decisions.sqlite") as conn:
        made = [json.loads(text) for (text,) in conn.execute(
            "SELECT decision_json FROM decisions WHERE configuration = 'C0'")]
    called = [d for d in made if any(r["rule_id"] == trials.ai.USAGE_RULE_ID for r in d["reasons"])]
    assert called
    for d in called:
        (record,) = [r for r in d["reasons"] if r["rule_id"] == trials.ai.SPEC_BLOCK_RULE_ID]
        assert json.loads(record["text"]) == summary["meta"]["ai"]["spec_block"]
