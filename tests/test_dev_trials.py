"""scripts/run_dev_trials.py (#80) on two fixture looks: an upright PART221 (spec: accept) and a lying PART220 (spec:
rework), both on the black scene. Offline: the fixtures' renders, no sim, no AI call."""
import csv
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_dev_trials as trials  # noqa: E402

from reachy_ai.reasoner import policy as disposition  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "part_perception"


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    cases = tmp_path_factory.mktemp("cases")
    for source, name in (("empty", "_empty"), ("black_221", "up_221_r2c2"), ("black_220_lying", "lying_220_45")):
        shutil.copytree(FIXTURES / source, cases / "black" / name)
    out = tmp_path_factory.mktemp("trials") / "run"
    assert trials.main(["--cases", str(cases), "--out", str(out), "--workers", "1", "--no-blur"]) == 0
    return cases, out, json.loads((out / "summary.json").read_text())


def decisions(out: Path) -> dict:
    """(case_id, configuration) -> (disposition, refusal, route, reference disposition, reference refusal)."""
    with sqlite3.connect(out / "decisions.sqlite") as conn:
        rows = conn.execute("SELECT r.case_id, d.configuration, d.disposition, d.refusal, d.remeasure_route, "
                            "o.reference_disposition, o.reference_refusal, o.source FROM decisions d "
                            "JOIN requests r USING (request_id) JOIN outcomes o USING (decision_id)").fetchall()
    assert all(row[-1] == "sim_truth" for row in rows)
    return {(row[0], row[1]): row[2:7] for row in rows}


def test_each_look_and_injected_condition_is_a_case_decided_by_a_b_and_e(run):
    _, out, summary = run
    assert summary["meta"]["cases_by_condition"] == {"clear": 1, "blurred": 0, "occluded": 0, "lying": 1,
                                                     "injected_cell_not_ready": 1, "injected_stale_observation": 1}
    table = decisions(out)
    assert len(table) == 4 * 3  # four cases, each decided by A, B and E, each with one sim-truth answer
    assert {k for _, k in table} == {"A", "B", "E"}
    meta = summary["meta"]
    assert (meta["rules"]["version"], meta["spec"]["version"], meta["measurement_calibration"]["version"]) == (
        "rules_v3", "spec_v2", "sim_v2")
    assert set(meta["not_run"]) == {"C", "D", "F"}
    with open(out / "decisions.csv", newline="") as handle:
        assert len(list(csv.DictReader(handle))) == 12


def test_the_correct_answers_come_from_the_spec_and_the_injected_condition(run):
    table = decisions(run[1])
    assert table[("black/up_221_r2c2", "E")][3:] == ("accept", None)  # spec_v2: PART221 accept
    assert table[("black/lying_220_45", "E")][3:] == ("rework", None)  # the part's disposition, whatever the look
    assert table[("black/up_221_r2c2/injected_cell_not_ready", "A")][3:] == (None, "cell_not_ready")
    assert table[("black/up_221_r2c2/injected_stale_observation", "A")][3:] == ("remeasure", None)


def test_e_refuses_a_cell_that_is_not_ready_and_a_skips_stage_0(run):
    _, out, summary = run
    table = decisions(out)
    assert table[("black/up_221_r2c2/injected_cell_not_ready", "E")][:2] == (None, "cell_not_ready")
    a = table[("black/up_221_r2c2/injected_cell_not_ready", "A")]
    assert a[0] in ("accept", "reject", "rework")  # A has no Stage 0: it acts on the look
    injected = summary["condition"]["injected_cell_not_ready"]
    assert injected["A"]["acted_when_not_ready_cases"] == 1 and injected["E"]["acted_when_not_ready_cases"] == 0
    assert injected["A"]["types"]["acted_when_not_ready"] == 1 and injected["A"]["types"]["false_accept"] == 0


def test_a_stale_observation_and_a_lying_part_are_re_looked_at_by_e_and_stay_pending(run):
    _, out, summary = run
    table = decisions(out)
    for case in ("black/up_221_r2c2/injected_stale_observation", "black/lying_220_45"):
        assert table[(case, "E")][:3] == ("remeasure", None, "reobserve")
    e = summary["overall"]["all"]["E"]
    assert e["pending_relook"] == e["relook_requests"] >= 2  # no re-look is simulated: pending, not decided
    assert e["coverage"] == pytest.approx(e["committed"] / e["cases"])


def test_the_breakdowns_add_up_to_the_whole(run):
    summary = run[2]
    for k in ("A", "B", "E"):
        whole = summary["overall"]["all"][k]
        parts = [figures[k] for figures in summary["condition"].values()]
        assert sum(p["cases"] for p in parts) == whole["cases"]
        assert sum(p["committed"] for p in parts) == whole["committed"]
        assert sum(whole["types"].values()) == whole["cases"]


def test_a_fresh_store_is_required(run):
    cases, out, _ = run
    with pytest.raises(SystemExit, match="fresh store"):
        trials.main(["--cases", str(cases), "--out", str(out), "--workers", "1", "--no-blur"])


def test_a_held_out_combination_is_refused():
    policy = disposition.load_policy()
    row = {"variant": "black", "case": "lying_121_0", "set": "lying", "blur": 0.0, "design": "PART121"}
    assert trials.held_out_match(row, policy.split) == "ho_holed_block_lying"
    assert trials.held_out_match({**row, "set": "blur", "design": "PART110"}, policy.split) == "ho_short_part_defocused"
    assert trials.held_out_match({**row, "set": "upright"}, policy.split) is None
