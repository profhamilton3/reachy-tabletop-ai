"""scripts/select_c_sample.py (#80): the configuration-C sample's strata, judged on each case's first look and E's
final decision from a stored run, chosen with a recorded seed. Offline: fixture requests, no call."""
import dataclasses
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import select_c_sample as sample  # noqa: E402

from reachy_ai.reasoner import contract as c  # noqa: E402
from reachy_ai.reasoner import policy as p  # noqa: E402
from reachy_ai.reasoner import store as s  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "disposition" / "valid" / "request"
POLICY, SHA = p.load_policy(), "abcdef1"
NOT_READY = c.Health(cell_ready=False, precapture=None)
UNMEASURED = {"height_mm": None, "width_mm": None, "hole": c.Hole("unknown", None), "orientation": "unknown"}

# case id -> (fixture, condition, not ready?) and the stratum it belongs to (None: no stratum)
CASES = {
    "pool/measured": ("spec_part110", "non_spec", False, "pool_measured"),
    "pool/nothing": ("spec_part110", "non_spec", False, None),
    "cnr/measured": ("spec_part221", "injected_cell_not_ready", True, "not_ready_measured"),
    "cnr/nothing": ("spec_part221", "injected_cell_not_ready", True, None),
    "stale/one": ("spec_part120", "injected_stale_observation", False, "stale"),
    "clear/accept": ("spec_part221", "clear", False, "natural_e_commits"),
    "lying/reject": ("spec_part210", "lying", False, "natural_e_commits"),
    "clear/remeasure": ("spec_part111", "clear", False, None),
}


@pytest.fixture
def run(tmp_path):
    with s.DecisionStore.open(tmp_path / "decisions.sqlite") as store:
        for case_id, (fixture, _, not_ready, _) in CASES.items():
            base = c.loads_request((FIXTURES / f"{fixture}.json").read_text())
            request = dataclasses.replace(base, request_id=f"req-{case_id}",
                                          case=dataclasses.replace(base.case, case_id=case_id))
            if not_ready:
                request = dataclasses.replace(request, health=NOT_READY)
            if case_id.endswith("/nothing"):  # no height, width, hole state or orientation
                request = dataclasses.replace(request, observation=dataclasses.replace(request.observation,
                                                                                       **UNMEASURED))
            store.record(request, p.decide(request, POLICY, "E", SHA))
    (tmp_path / "looks.json").write_text(json.dumps([{"case_id": k, "condition": v[1]} for k, v in CASES.items()]))
    return tmp_path


def test_each_case_falls_in_its_stratum_or_none(run):
    available = sample.pools(run)
    expected = {stratum: sorted(k for k, v in CASES.items() if v[3] == stratum) for stratum in sample.STRATA}
    assert available == expected


def test_the_choice_is_fixed_by_the_seed_and_recorded(run, tmp_path):
    out = tmp_path / "selection.json"
    assert sample.main([str(run), "--per-stratum", "1", "--seed", "7", "--out", str(out)]) == 0
    first = json.loads(out.read_text())
    assert first["seed"] == 7 and first["per_stratum"] == 1 and len(first["all_case_ids"]) == 4
    assert first["available"] == {"pool_measured": 1, "not_ready_measured": 1, "stale": 1, "natural_e_commits": 2}
    again = sample.select(sample.pools(run), 1, 7)
    assert again == first["case_ids"]
    picks = {seed: sample.select(sample.pools(run), 1, seed)["natural_e_commits"][0] for seed in range(20)}
    assert set(picks.values()) == {"clear/accept", "lying/reject"}  # the seed decides, and both are reachable


def test_a_stratum_too_small_for_the_sample_is_refused(run):
    with pytest.raises(SystemExit, match="fewer than 2"):
        sample.select(sample.pools(run), 2, 1)
