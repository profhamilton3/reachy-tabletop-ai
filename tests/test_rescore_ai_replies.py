"""scripts/rescore_ai_replies.py (#83): stored AI decisions re-checked under today's reply checks, with no call."""
import dataclasses
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rescore_ai_replies as rescore  # noqa: E402

from reachy_ai.reasoner import ai  # noqa: E402
from reachy_ai.reasoner import contract as c  # noqa: E402
from reachy_ai.reasoner import policy as p  # noqa: E402
from reachy_ai.reasoner import store as s  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "disposition" / "valid" / "request"
POLICY, PROMPT, SHA = p.load_policy(), ai.load_prompt(), "abcdef1"
PLACEHOLDER = '{"answer":"cell_not_ready","confidence":0.0,"rationale":"Placeholder."}'
GOOD = '{"answer":"accept","confidence":0.8,"rationale":"every measurement is inside its tolerance"}'


class Stub(ai.Provider):
    model = "model-stub"

    def __init__(self, text):
        self.text, self.calls = text, 0

    def complete(self, system, user):
        self.calls += 1
        return ai.Reply(self.text, "end_turn")


def request(case_id):
    base = c.loads_request((FIXTURES / "spec_part221.json").read_text())
    return dataclasses.replace(base, request_id=f"req-{case_id}", case=dataclasses.replace(base.case, case_id=case_id))


def test_the_placeholder_is_re_scored_invalid_and_the_store_is_left_as_it_was(tmp_path, monkeypatch):
    path = tmp_path / "decisions.sqlite"
    with s.DecisionStore.open(path) as store:
        with monkeypatch.context() as patch:  # recorded under the checks before 2026-11-30
            patch.setattr(ai, "check_reply", lambda text, req: (json.loads(text)["answer"], 0.0))
            ai.decide_once(ai.AIReasoner(Stub(PLACEHOLDER)), store, request("case-1"), POLICY, PROMPT, "C", SHA)
        ai.decide_once(ai.AIReasoner(Stub(GOOD)), store, request("case-2"), POLICY, PROMPT, "C", SHA)
        store.record(request("case-3"), p.decide(request("case-3"), POLICY, "E", SHA))
    stored = path.read_bytes()
    assert rescore.main([str(tmp_path)]) == 0
    result = json.loads((tmp_path / "rescored.json").read_text())
    assert (result["ai_decisions"], result["with_a_reply"]) == (2, 2)
    (change,) = result["changed"]
    assert (change["case_id"], change["before"], change["after"]) == ("case-1", "refusal:cell_not_ready",
                                                                        "refusal:reasoner_invalid")
    assert "fewer than 5 words" in change["why"]
    assert path.read_bytes() == stored  # read-only
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT refusal FROM decisions WHERE decision_id=1").fetchone() == ("cell_not_ready",)


def test_a_missing_store_is_refused(tmp_path):
    with pytest.raises(SystemExit, match="does not exist"):
        rescore.main([str(tmp_path)])
