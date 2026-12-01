"""#83: the AI reasoner (configurations C, D and F). Offline: the provider and the SDK client are stubs."""
import dataclasses
import hashlib
import inspect
import json
import logging
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from reachy_ai.reasoner import ai
from reachy_ai.reasoner import contract as c
from reachy_ai.reasoner import policy as p
from reachy_ai.reasoner import store as s

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "disposition" / "valid" / "request"
POLICY = p.load_policy()
PROMPT = ai.load_prompt()
PROMPTS = {k: ai.prompt_for(k) for k in ai.AI_CONFIGURATIONS}
SHA = "abcdef1"
SECRET = "sk-ant-test-SECRET-0123456789"
COMMITTING = ("accept", "reject", "rework")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    for name in (ai.ENABLE_ENV, ai.MODEL_ENV, ai.KEY_ENV):
        monkeypatch.delenv(name, raising=False)


def reply(answer="accept", confidence=0.8, rationale="the model's own words about the part", **extra):
    return json.dumps({"answer": answer, "confidence": confidence, "rationale": rationale, **extra})


class Stub(ai.Provider):
    model = "model-stub"

    def __init__(self, text=None, stop_reason="end_turn", error=None):
        self.text, self.stop_reason, self.error = reply() if text is None else text, stop_reason, error
        self.calls = []

    def complete(self, system, user):
        self.calls.append((system, user))
        if self.error is not None:
            raise self.error
        return ai.Reply(self.text, self.stop_reason)


def request(design="PART221", case_id="case-1", count=0, **observation):
    base = c.loads_request((FIXTURES / ("spec_%s.json" % design.lower())).read_text())
    return dataclasses.replace(
        base, request_id=f"req-{case_id}-{count}", reobservation_count=count,
        case=dataclasses.replace(base.case, case_id=case_id),
        observation=dataclasses.replace(base.observation, **observation))


def blurred(req):
    flags = dataclasses.replace(req.observation.sufficiency, blurred=True)
    return dataclasses.replace(req, observation=dataclasses.replace(req.observation, sufficiency=flags))


def with_twin(req, **feasible):
    return dataclasses.replace(req, twin=c.Twin(part_pose=None, path_feasibility=tuple(feasible.items())))


UNMEASURED = {"height_mm": None, "width_mm": None, "hole": c.Hole("unknown", None), "orientation": "unknown"}
CAP = 1 + POLICY.rules.max_reobservations  # the first look and the re-observations


def decision_of(d):
    return d.disposition, d.refusal, d.remeasure_route


def not_ready(req):
    return dataclasses.replace(req, health=c.Health(cell_ready=False, precapture=None))


ALL_PATHS = {"left_tray": True, "right_tray": True, "rework_tray": True}


def prompt_of(configuration):
    """Each configuration's own prompt: prompt_c0 for C0 (the AI alone), prompt_v2 for the others."""
    return PROMPTS.get(configuration, PROMPT)  # a configuration that is not an AI one is refused before its prompt


BLOCK = ai.spec_block(POLICY.spec)
BLOCK_REASON = c.Reason(ai.SPEC_BLOCK_RULE_ID, json.dumps({"version": BLOCK.version, "sha256": BLOCK.sha256},
                                                          sort_keys=True))


def without_block(decision):
    """The decision without its spec-block record, which must be the default block's, once, iff a call was made."""
    blocks = [r for r in decision.reasons if r.rule_id == ai.SPEC_BLOCK_RULE_ID]
    assert blocks in ([], [BLOCK_REASON])
    return dataclasses.replace(decision, reasons=tuple(r for r in decision.reasons if r not in blocks))


def run(req, configuration, stub):
    return without_block(ai.AIReasoner(stub).decide(req, POLICY, prompt_of(configuration), configuration, SHA))


def rules_of(decision):
    return [r.rule_id for r in decision.reasons if r.rule_id != ai.SPEC_BLOCK_RULE_ID]


def words_shown(decision):
    return " ".join(r.text for r in decision.reasons if r.rule_id != ai.RAW_REPLY_RULE_ID)


# ---------------------------------------------------------------- good replies

@pytest.mark.parametrize("configuration", ai.AI_CONFIGURATIONS)
@pytest.mark.parametrize("answer", ai.ANSWERS)
def test_every_allowed_answer_makes_a_valid_decision(configuration, answer):
    req = with_twin(request(), **ALL_PATHS)
    if answer == "cell_not_ready":  # an answer only where the cell is not ready (owner, 2026-11-30)
        if configuration == "F":
            pytest.skip("in F, E refuses a cell that is not ready before any call")
        req = not_ready(req)
    stub = Stub(reply(answer))
    decision = run(req, configuration, stub)
    assert c.loads_decision(c.dumps(decision)) == decision  # the R1 schema accepts it, through the wire form
    if answer in c.DISPOSITIONS:
        assert (decision.disposition, decision.refusal) == (answer, None)
    else:
        assert (decision.disposition, decision.refusal) == (None, answer)
    assert decision.remeasure_route == ("reobserve" if answer == "remeasure" else None)  # the first look
    assert decision.destination == {"accept": "left_tray", "reject": "right_tray",
                                    "rework": "rework_tray"}.get(answer, "none")
    assert (decision.configuration, decision.model_id, decision.confidence) == (configuration, "model-stub", 0.8)
    assert decision.policy == dataclasses.replace(POLICY.hashes(), prompt_sha256=prompt_of(configuration).sha256)
    assert rules_of(decision)[0] == "AI" and decision.reasons[-1] == c.Reason(ai.RAW_REPLY_RULE_ID, stub.text)
    assert "the model's own words" not in words_shown(decision)
    assert len(stub.calls) == 1


def test_reasoner_invalid_is_not_an_answer_the_model_may_give():
    assert "reasoner_invalid" not in ai.ANSWERS
    assert set(ai.ANSWERS) == set(c.DISPOSITIONS) | set(c.REFUSALS) - {"reasoner_invalid"}
    assert ai.REPLY_SCHEMA["properties"]["answer"]["enum"] == list(ai.ANSWERS)
    assert ai.REPLY_SCHEMA["additionalProperties"] is False


@pytest.mark.parametrize("configuration", ["A", "B", "E", "Z"])
def test_a_deterministic_configuration_is_not_run_here(configuration):
    stub = Stub()
    with pytest.raises(ai.ReasonerError, match="not an AI configuration"):
        run(request(), configuration, stub)
    assert stub.calls == []


# ---------------------------------------------------------------- bad replies

BAD = {
    "empty": "",
    "prose": "I think we should accept it.",
    "prose around the object": "Here it is: " + reply() + " Done.",
    "fenced": "```json\n" + reply() + "\n```",
    "a list": "[]",
    "a string": '"accept"',
    "a missing field": json.dumps({"answer": "accept", "confidence": 0.8}),
    "an extra field": reply(destination="left_tray"),
    "joint values": reply(joints=[0.1, 0.2, 0.3]),
    "an unknown answer": reply("ship_it"),
    "a motion word": reply("move_arm"),
    "the code's own refusal": reply("reasoner_invalid"),
    "an answer that is a list": reply(["accept"]),
    "confidence above 1": reply(confidence=1.5),
    "confidence below 0": reply(confidence=-0.1),
    "confidence as text": reply(confidence="0.8"),
    "confidence as a bool": reply(confidence=True),
    "NaN confidence": '{"answer": "accept", "confidence": NaN, "rationale": "x"}',
    "a repeated key": '{"answer": "reject", "answer": "accept", "confidence": 0.8, "rationale": "x"}',
    "a rationale that is not text": reply(rationale={"joint": 1}),
    "a rationale of four words": reply(rationale="the part looks fine"),
    "the pilot's placeholder": '{"answer":"cell_not_ready","confidence":0.0,"rationale":"Placeholder."}',
    "cell_not_ready on a ready cell": reply("cell_not_ready", rationale="the cell does not look ready to me"),
    "deep nesting": "[" * 100000,
}


@pytest.mark.parametrize("configuration", ai.AI_CONFIGURATIONS)
@pytest.mark.parametrize("text", BAD.values(), ids=BAD.keys())
def test_an_invalid_reply_is_the_refusal_reasoner_invalid_never_a_disposition(configuration, text):
    decision = run(with_twin(request(), **ALL_PATHS), configuration, Stub(text))
    assert (decision.disposition, decision.refusal, decision.destination) == (None, "reasoner_invalid", "none")
    assert decision.confidence is None and rules_of(decision) == ["AI", ai.RAW_REPLY_RULE_ID]
    assert decision.reasons[1].text == (text or ai.EMPTY_REPLY)  # every reply is kept
    assert c.loads_decision(c.dumps(decision)) == decision


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal", "pause_turn", None, "something_new"])
def test_a_reply_that_did_not_end_normally_is_invalid_even_if_it_parses(stop_reason):
    decision = run(request(), "C", Stub(reply(), stop_reason=stop_reason))
    assert decision.refusal == "reasoner_invalid"
    assert "stop reason" in decision.reasons[0].text and "something_new" not in decision.reasons[0].text


def test_a_lone_surrogate_in_the_reply_can_still_be_stored_and_exported(tmp_path):
    with s.DecisionStore.open(tmp_path / "d.sqlite") as store:
        ai.decide_once(ai.AIReasoner(Stub("\udcff broken")), store, request(), POLICY, PROMPT, "C", SHA)
        store.export_csv(tmp_path / "d.csv")


class StatusError(Exception):
    status_code = 401


@pytest.mark.parametrize("error, label", [
    (StatusError(f"401 invalid x-api-key {SECRET} at https://example.invalid"), "StatusError 401"),
    (ConnectionError(f"host unreachable, header {SECRET}"), "ConnectionError"),
    (TimeoutError(), "TimeoutError"),
    (ai.ProviderError("no API key in the environment"), "no API key in the environment"),
])
def test_a_failed_call_is_reasoner_invalid_and_never_logs_the_message(caplog, error, label):
    stub = Stub(error=error)
    with caplog.at_level(logging.DEBUG):
        decision = run(request(), "C", stub)
    assert decision.refusal == "reasoner_invalid" and rules_of(decision) == ["AI"]
    assert label in decision.reasons[0].text and label in caplog.text
    for text in (caplog.text, c.dumps(decision)):
        assert SECRET not in text and "example.invalid" not in text


# ---------------------------------------------------------------- what the model sees

def test_the_model_never_sees_names_the_split_or_the_injected_degradation():
    base = request()
    secretive = dataclasses.replace(
        blurred(base), degradation=("blurred",), request_id="req-SECRET-REQUEST",
        case=c.Case(case_id="case-SECRET-CASE", split="held_out", expected_design_id=None,
                    instance_id="PART221-SECRET-INSTANCE", lot="SECRET-LOT"),
        observation=dataclasses.replace(blurred(base).observation,
                                        bundle=c.Bundle("outputs/SECRET-BUNDLE.zip", "a" * 64)))
    for configuration in ai.AI_CONFIGURATIONS:
        document = ai.model_input(secretive, configuration)
        text = json.dumps(document)
        for hidden in ("SECRET", "PART221", "held_out", "sim_truth", "degradation", "a" * 64, "2026-"):
            assert hidden not in text, hidden
        assert set(document["observation"]) == {"kind", "height_mm", "width_mm", "hole", "orientation",
                                                "sufficiency"}
        assert document["observation"]["sufficiency"]["blurred"] is True


def test_only_d_and_f_see_the_twin_and_only_its_path_feasibility():
    req = dataclasses.replace(request(), twin=c.Twin(
        part_pose=c.PartPose((0.2, 0.0, -0.3), (1.0, 0.0, 0.0, 0.0)), path_feasibility=(("left_tray", False),)))
    assert "twin" not in ai.model_input(req, "C")
    for configuration in ("D", "F"):
        assert ai.model_input(req, configuration)["twin"] == {"path_feasibility": {"left_tray": False}}
        assert ai.model_input(request(), configuration)["twin"] is None


def test_the_system_prompt_is_the_file_then_the_spec_block_without_costs_names_or_rules():
    text = ai.system_prompt(PROMPT, POLICY.spec)
    assert text.startswith(PROMPT.text.rstrip())
    assert text.endswith("## Specification\n\n" + ai.spec_block(POLICY.spec).text)
    document = json.loads(text.split("## Specification\n", 1)[1])
    assert [d["design"] for d in document["designs"]] == [d.design for d in POLICY.spec.designs]
    assert set(document["tolerances_mm"]) == set(p.TOLERANCES)
    for hidden in ("scoring_costs", "false_accept", "acted_when_not_ready", "R10", "held_out", "TBD", "Siva",
                   "Terrance", "Willis"):
        assert hidden not in text


def test_the_prompt_hash_is_of_the_file_as_it_is_read(tmp_path):
    path = ROOT / "config" / "disposition" / "prompt_v2.md"
    assert (PROMPT.version, PROMPT.sha256) == ("prompt_v2", hashlib.sha256(path.read_bytes()).hexdigest())
    (tmp_path / ai.PROMPT_FILE).write_text("edited")
    assert ai.load_prompt(tmp_path).sha256 != PROMPT.sha256
    (tmp_path / ai.PROMPT_FILE).write_text("  \n")
    with pytest.raises(p.PolicyError, match="empty"):
        ai.load_prompt(tmp_path)
    with pytest.raises(p.PolicyError, match="prompt_v9"):
        ai.load_prompt(tmp_path, "prompt_v9.md")


# ---------------------------------------------------------------- one call per observation, capped per case

@pytest.fixture
def store(tmp_path):
    with s.DecisionStore.open(tmp_path / "decisions.sqlite") as opened:
        yield opened


@pytest.mark.parametrize("configuration", ai.AI_CONFIGURATIONS)
@pytest.mark.parametrize("count, route", [(0, "reobserve"), (1, "reobserve"), (2, "refer"), (3, "refer")])
def test_an_ai_remeasure_is_reobserve_until_the_limit_then_refer(configuration, count, route):
    decision = run(request(count=count), configuration, Stub(reply("remeasure")))
    assert decision_of(decision) == ("remeasure", None, route)
    said = decision.reasons[0].text
    assert (f"Re-observation {count + 1} of 2" in said) if route == "reobserve" else ("refer" in said)


@pytest.mark.parametrize("stub", [Stub(), Stub("nonsense"), Stub(error=TimeoutError())],
                         ids=["answered", "invalid", "failed"])
def test_one_call_per_observation_whatever_came_back(stub):
    stub.calls = []
    reasoner = ai.AIReasoner(stub)
    reasoner.decide(request(), POLICY, PROMPT, "C", SHA)
    with pytest.raises(ai.AlreadyCalled, match="req-case-1-0 .* reobservation_count \\+ 1"):
        reasoner.decide(request(), POLICY, PROMPT, "C", SHA)
    assert len(stub.calls) == 1
    reasoner.decide(request(count=1), POLICY, PROMPT, "C", SHA)        # a new look at the same case
    reasoner.decide(request(), POLICY, PROMPT, "D", SHA)               # another configuration of the ablation
    reasoner.decide(request(case_id="case-2"), POLICY, PROMPT, "C", SHA)  # another case
    assert len(stub.calls) == 4


@pytest.mark.parametrize("configuration", ai.AI_CONFIGURATIONS)
def test_at_most_three_calls_per_case_the_first_look_and_two_re_observations(configuration):
    assert CAP == 3
    stub = Stub(reply("remeasure"))
    reasoner = ai.AIReasoner(stub)
    routes = [reasoner.decide(request(count=n), POLICY, prompt_of(configuration), configuration, SHA).remeasure_route
              for n in range(CAP)]
    assert routes == ["reobserve", "reobserve", "refer"]
    fourth = request(count=3)
    # the cap counts calls: a new request that claims to be a first look is refused too
    understated = dataclasses.replace(request(count=0), request_id="req-case-1-again")
    for again in (fourth, understated):
        with pytest.raises(ai.AlreadyCalled, match="has had its 3 AI decisions"):
            reasoner.decide(again, POLICY, prompt_of(configuration), configuration, SHA)
    assert len(stub.calls) == CAP


def test_the_cap_is_es_re_observation_limit():
    rules = dataclasses.replace(POLICY.rules, max_reobservations=0)
    policy = dataclasses.replace(POLICY, rules=rules)
    reasoner = ai.AIReasoner(Stub(reply("remeasure")))
    assert reasoner.decide(request(), policy, PROMPT, "C", SHA).remeasure_route == "refer"
    with pytest.raises(ai.AlreadyCalled, match="has had its 1 AI decision"):
        reasoner.decide(request(count=1), policy, PROMPT, "C", SHA)


def test_both_limits_survive_a_restart_and_record_what_the_issue_asks_for(tmp_path):
    path, stubs, made = tmp_path / "decisions.sqlite", [], []
    for count in range(CAP):  # a new process for each look
        stubs.append(Stub(reply("remeasure")))
        with s.DecisionStore.open(path) as store:
            made.append(ai.decide_once(ai.AIReasoner(stubs[-1]), store, request(count=count), POLICY, PROMPT,
                                       "C", SHA))
    with s.DecisionStore.open(path) as store:
        last = Stub()
        for again, why in ((request(count=1), "has had its one AI decision"), (request(count=3), "its 3 AI")):
            with pytest.raises(ai.AlreadyCalled, match=why):
                ai.decide_once(ai.AIReasoner(last), store, again, POLICY, PROMPT, "C", SHA)
        assert last.calls == [] and [len(stub.calls) for stub in stubs] == [1, 1, 1]
        decision_id, first = made[0]
        assert store.get(decision_id)[1] == first
        rows = store._query("SELECT * FROM decisions ORDER BY decision_id")
        assert len(rows) == CAP
        assert (rows[0]["model_id"], rows[0]["prompt_sha256"]) == ("model-stub", PROMPT.sha256)
        reasons = json.loads(rows[0]["decision_json"])["reasons"]
        assert reasons[-1] == {"rule_id": ai.SPEC_BLOCK_RULE_ID, "text": BLOCK_REASON.text}
        assert reasons[-2]["text"] == stubs[0].text


@pytest.mark.parametrize("change, error", [
    (lambda r: dataclasses.replace(r, case=dataclasses.replace(r.case, split="held_out")), s.LeakageError),
    (lambda r: dataclasses.replace(r, source="robot", input_source="perceived", observation=dataclasses.replace(
        r.observation, bundle=c.Bundle("a.zip", "a" * 64))), s.DecisionStoreError),
])
def test_no_call_is_spent_on_a_request_the_store_would_refuse(store, change, error):
    first = request()
    store.record(first, p.decide(first, POLICY, "E", SHA))
    stub = Stub()
    with pytest.raises(error):
        ai.decide_once(ai.AIReasoner(stub), store, change(request(count=1)), POLICY, PROMPT, "C", SHA)
    assert stub.calls == []


def test_a_call_whose_record_failed_is_still_spent(store, monkeypatch):
    stub = Stub()
    reasoner = ai.AIReasoner(stub)
    monkeypatch.setattr(store, "record", lambda *a: (_ for _ in ()).throw(s.DecisionStoreError("disk full")))
    with pytest.raises(s.DecisionStoreError, match="disk full"):
        ai.decide_once(reasoner, store, request(), POLICY, PROMPT, "C", SHA)
    with pytest.raises(ai.AlreadyCalled):
        ai.decide_once(reasoner, store, request(), POLICY, PROMPT, "C", SHA)
    assert len(stub.calls) == 1


def test_the_cap_adds_the_stored_calls_to_those_whose_record_failed(store, monkeypatch):
    for count in range(2):  # recorded by an earlier process
        ai.decide_once(ai.AIReasoner(Stub()), store, request(count=count), POLICY, PROMPT, "C", SHA)
    stub = Stub()
    reasoner = ai.AIReasoner(stub)
    monkeypatch.setattr(store, "record", lambda *a: (_ for _ in ()).throw(s.DecisionStoreError("disk full")))
    with pytest.raises(s.DecisionStoreError, match="disk full"):
        ai.decide_once(reasoner, store, request(count=2), POLICY, PROMPT, "C", SHA)
    with pytest.raises(ai.AlreadyCalled, match="its 3 AI"):
        ai.decide_once(reasoner, store, request(count=3), POLICY, PROMPT, "C", SHA)
    assert len(stub.calls) == 1


def test_threads_on_different_looks_of_one_case_stop_at_the_cap(tmp_path):
    stub, refused = Stub(), []
    reasoner = ai.AIReasoner(stub)
    start = threading.Barrier(5)

    def work(count):
        start.wait()
        with s.DecisionStore.open(tmp_path / "decisions.sqlite") as store:
            try:
                ai.decide_once(reasoner, store, request(count=count), POLICY, PROMPT, "C", SHA)
            except ai.AlreadyCalled:
                refused.append(True)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert (len(stub.calls), len(refused)) == (CAP, 5 - CAP)


def test_two_threads_on_one_observation_make_one_call(tmp_path):
    stub, refused = Stub(), []
    reasoner = ai.AIReasoner(stub)
    start = threading.Barrier(4)

    def work():
        start.wait()
        with s.DecisionStore.open(tmp_path / "decisions.sqlite") as store:
            try:
                ai.decide_once(reasoner, store, request(), POLICY, PROMPT, "C", SHA)
            except ai.AlreadyCalled:
                refused.append(True)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert (len(stub.calls), len(refused)) == (1, 3)


def test_extra_reasons_are_recorded_with_the_decision(store):
    note = c.Reason("LEARNING", "tagged")
    decision_id, made = ai.decide_once(ai.AIReasoner(Stub()), store, request(), POLICY, PROMPT, "C", SHA, (note,))
    assert made.reasons[-1] == note and store.get(decision_id)[1] == made


# ---------------------------------------------------------------- F: E is a refusal-only veto

@pytest.mark.parametrize("req, refusal, rule", [
    (not_ready(request()), "cell_not_ready", "R1"),
    (request(height_mm=c.Measurement(90.0, 0.5)), "spec_unknown", "R7"),
    (with_twin(request(), left_tray=False), "beyond_capability", "R9"),
    (with_twin(request(), right_tray=True), "insufficient_evidence", "R9"),
])
def test_when_e_refuses_f_is_that_refusal_and_no_call_is_made(req, refusal, rule):
    stub = Stub(reply("accept"))
    decision = run(req, "F", stub)
    assert (decision.refusal, rules_of(decision)) == (refusal, [rule])
    assert stub.calls == [] and "the AI reasoner was not called" in decision.reasons[0].text
    assert (decision.model_id, decision.policy.prompt_sha256, decision.confidence) == (
        "model-stub", PROMPT.sha256, None)


@pytest.mark.parametrize("req", [blurred(request()), blurred(request(count=1)), blurred(request(count=2)),
                                 request(**UNMEASURED), request(count=2, **UNMEASURED)],
                         ids=["blurred", "blurred 2nd look", "blurred 3rd look", "nothing measured",
                              "nothing measured 3rd look"])
@pytest.mark.parametrize("stub", [Stub(reply("accept")), Stub("nonsense"), Stub(error=TimeoutError())],
                         ids=["answers", "invalid", "fails"])
def test_when_e_says_remeasure_f_is_es_decision_and_no_call_is_made(req, stub):
    stub.calls = []
    e = p.decide(req, POLICY, "E", SHA)
    assert e.disposition == "remeasure"
    route = "reobserve" if req.reobservation_count < POLICY.rules.max_reobservations else "refer"
    assert e.remeasure_route == route  # E's re-look, then E's referral at the limit
    f = run(req, "F", stub)
    assert stub.calls == []
    assert decision_of(f) == decision_of(e) and f.destination == "none" and f.confidence is None
    assert f.reasons[:-1] == e.reasons  # E's reasons, the deciding one first
    assert f.reasons[-1].rule_id == ai.AI_RULE_ID and "not called" in f.reasons[-1].text
    assert ai.RAW_REPLY_RULE_ID not in rules_of(f) and ai.USAGE_RULE_ID not in rules_of(f)
    assert (f.model_id, f.policy.prompt_sha256) == ("model-stub", PROMPT.sha256)
    assert c.loads_decision(c.dumps(f)) == f


@pytest.mark.parametrize("answer", COMMITTING)
def test_d_commits_where_e_asks_to_remeasure_and_f_does_not(answer):
    assert run(blurred(request()), "D", Stub(reply(answer))).disposition == answer
    assert run(blurred(request()), "F", Stub(reply(answer))).disposition == "remeasure"


def test_a_disagreement_between_committed_dispositions_is_not_a_veto():
    assert p.decide(request(), POLICY, "E", SHA).disposition == "accept"
    assert run(request(), "F", Stub(reply("reject"))).disposition == "reject"


REQUESTS = [c.loads_request(path.read_text()) for path in sorted(FIXTURES.glob("*.json"))]
REQUESTS += [blurred(request()), not_ready(request()), with_twin(request(), right_tray=False, left_tray=True)]


@pytest.mark.parametrize("answer", list(ai.ANSWERS) + ["nonsense"])
def test_across_every_fixture_f_is_d_a_refusal_or_es_remeasure_and_never_commits_alone(answer):
    text = reply(answer)
    for req in REQUESTS:
        e = p.decide(req, POLICY, "E", SHA)
        d, f = (run(req, name, Stub(text)) for name in ("D", "F"))
        refused = f.disposition is None and f.refusal is not None
        es_remeasure = e.disposition == "remeasure" and decision_of(f) == decision_of(e)
        assert decision_of(f) == decision_of(d) or refused or es_remeasure, req.request_id
        if e.disposition not in COMMITTING:
            assert f.disposition not in COMMITTING, req.request_id


# ---------------------------------------------------------------- nothing measured: no call, a re-look

@pytest.mark.parametrize("count, route", [(0, "reobserve"), (1, "reobserve"), (2, "refer")])
@pytest.mark.parametrize("configuration", ["C", "D"])
def test_with_nothing_measured_c_and_d_re_look_without_calling_the_ai(configuration, count, route):
    req = with_twin(request(count=count, **UNMEASURED), **ALL_PATHS)
    assert req.case.expected_design_id == "PART221" and req.observation.kind == "cylinder"  # tempting, not enough
    stub = Stub(reply("accept"))
    decision = run(req, configuration, stub)
    assert stub.calls == []
    assert decision_of(decision) == ("remeasure", None, route) and decision.destination == "none"
    assert rules_of(decision) == [ai.NO_MEASUREMENT_RULE_ID]
    assert "no observation measurements" in decision.reasons[0].text and "not called" in decision.reasons[0].text
    assert (decision.model_id, decision.policy.prompt_sha256, decision.confidence) == (
        "model-stub", PROMPT.sha256, None)
    assert c.loads_decision(c.dumps(decision)) == decision


@pytest.mark.parametrize("count", range(CAP))
def test_with_nothing_measured_c_d_and_f_route_as_e_does(count):
    req = request(count=count, **UNMEASURED)
    e = p.decide(req, POLICY, "E", SHA)
    for configuration in ai.AI_CONFIGURATIONS:
        stub = Stub(reply("accept"))
        assert decision_of(run(req, configuration, stub)) == decision_of(e) and stub.calls == []


@pytest.mark.parametrize("count", range(CAP))
@pytest.mark.parametrize("configuration", ["C", "D"])
def test_the_no_measurement_guard_never_re_looks_on_a_cell_that_is_not_ready(configuration, count):
    stub = Stub(reply("accept"))
    decision = run(not_ready(request(count=count, **UNMEASURED)), configuration, stub)
    assert stub.calls == [] and decision.remeasure_route is None
    assert decision_of(decision) == (None, "cell_not_ready", None)  # owner, 2026-11-30: the refusal says why
    assert rules_of(decision) == [ai.NO_MEASUREMENT_RULE_ID] and "not ready" in decision.reasons[0].text


@pytest.mark.parametrize("measured", [
    {"height_mm": c.Measurement(69.85, 0.5)}, {"width_mm": c.Measurement(49.2, 0.5)},
    {"hole": c.Hole("absent", None)}, {"hole": c.Hole("present", None)}, {"orientation": "upright"},
], ids=["height", "width", "no hole", "a hole", "orientation"])
@pytest.mark.parametrize("configuration", ["C", "D"])  # F asks only when E commits
def test_any_one_measurement_is_enough_to_ask_the_ai(configuration, measured):
    stub = Stub(reply("remeasure"))
    run(request(**{**UNMEASURED, **measured}), configuration, stub)
    assert len(stub.calls) == 1


def test_es_refusal_comes_before_the_missing_measurements_in_f():
    req = not_ready(request(**UNMEASURED))
    assert run(req, "F", Stub()).refusal == "cell_not_ready"
    for configuration in ("C", "D"):
        assert run(req, configuration, Stub()).refusal == "cell_not_ready"


def test_a_no_measurement_re_look_uses_up_that_look(store):
    stub = Stub()
    reasoner = ai.AIReasoner(stub)
    routes = [ai.decide_once(reasoner, store, request(count=count, **UNMEASURED), POLICY, PROMPT, "C",
                             SHA)[1].remeasure_route for count in range(CAP)]
    assert routes == ["reobserve", "reobserve", "refer"]
    with pytest.raises(ai.AlreadyCalled, match="its 3 AI"):
        ai.decide_once(reasoner, store, request(count=CAP), POLICY, PROMPT, "C", SHA)
    assert stub.calls == []


# ---------------------------------------------------------------- the twin gate in D and F

@pytest.mark.parametrize("configuration", ["D", "F"])
@pytest.mark.parametrize("paths, refusal", [({"right_tray": False, "left_tray": True}, "beyond_capability"),
                                            ({"left_tray": True}, "insufficient_evidence")])
def test_the_twin_gate_checks_the_ais_destination(configuration, paths, refusal):
    decision = run(with_twin(request(), **paths), configuration, Stub(reply("reject")))
    assert (decision.disposition, decision.refusal, decision.destination) == (None, refusal, "none")
    assert rules_of(decision) == ["R9", "AI", ai.RAW_REPLY_RULE_ID] and decision.confidence is None


@pytest.mark.parametrize("configuration", ["D", "F"])
def test_without_a_twin_block_the_check_is_skipped_and_recorded(configuration):
    decision = run(request(), configuration, Stub(reply("accept")))
    assert decision.disposition == "accept" and rules_of(decision) == ["AI", "R9", ai.RAW_REPLY_RULE_ID]
    assert "skipped" in decision.reasons[1].text


def test_c_has_no_twin_gate():
    decision = run(with_twin(request(), right_tray=False), "C", Stub(reply("reject")))
    assert (decision.disposition, rules_of(decision)) == ("reject", ["AI", ai.RAW_REPLY_RULE_ID])


# ---------------------------------------------------------------- off by default, and the key

def test_the_reasoner_is_off_unless_switched_on_and_given_a_key(monkeypatch, caplog):
    assert ai.build_reasoner() is None and "is off" in ai.off_reason()
    monkeypatch.setenv(ai.KEY_ENV, SECRET)
    assert ai.build_reasoner() is None                                  # a key alone switches nothing on
    for value in ("0", "false", "", "maybe"):
        monkeypatch.setenv(ai.ENABLE_ENV, value)
        assert ai.build_reasoner() is None
    monkeypatch.setenv(ai.ENABLE_ENV, "1")
    monkeypatch.delenv(ai.KEY_ENV)
    with caplog.at_level(logging.DEBUG):
        assert ai.build_reasoner() is None
    assert ai.KEY_ENV in ai.off_reason()
    monkeypatch.setenv(ai.KEY_ENV, SECRET)
    built = ai.build_reasoner()
    assert built.model == ai.DEFAULT_MODEL == "claude-opus-5-5"
    monkeypatch.setenv(ai.MODEL_ENV, "claude-sonnet-5-5")
    assert ai.build_reasoner().model == "claude-sonnet-5-5"
    assert SECRET not in caplog.text and SECRET not in repr(built.provider) + repr(vars(built.provider))


class _Block:
    def __init__(self, type, text=""):
        self.type, self.text = type, text


class _Client:
    """Stands in for anthropic.Anthropic: records what it was given."""
    made = []

    def __init__(self, **kwargs):
        self.options, self.requests, self.closed = kwargs, [], False
        self.messages = self
        _Client.made.append(self)

    usage = {"input_tokens": 530, "output_tokens": 812, "cache_creation_input_tokens": 0,
             "cache_read_input_tokens": 3100}

    def create(self, **kwargs):
        self.requests.append(kwargs)
        response = type("Response", (), {})()
        response.content = [_Block("thinking", "not part of the reply"), _Block("text", reply())]
        response.stop_reason = "end_turn"
        if _Client.usage is not None:
            response.usage = type("Usage", (), dict(_Client.usage, service_tier="standard"))()
        return response

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True


def test_the_provider_sends_one_request_with_no_retry_and_holds_no_key(monkeypatch, caplog):
    import anthropic

    _Client.made = []
    monkeypatch.setattr(anthropic, "Anthropic", _Client)
    monkeypatch.setenv(ai.KEY_ENV, SECRET)
    provider = ai.AnthropicProvider()
    with caplog.at_level(logging.DEBUG):
        decision = ai.AIReasoner(provider).decide(request(), POLICY, PROMPT, "C", SHA)
    (client,) = _Client.made
    assert client.options == {"api_key": SECRET, "max_retries": 0, "timeout": ai.DEFAULT_TIMEOUT_S}
    (sent,) = client.requests
    assert (sent["model"], sent["max_tokens"]) == ("claude-opus-5-5", ai.MAX_TOKENS)
    assert sent["output_config"] == {"effort": "medium",
                                     "format": {"type": "json_schema", "schema": ai.REPLY_SCHEMA}}
    assert set(sent) == {"model", "max_tokens", "system", "messages", "output_config"}  # no sampling, no budget
    assert json.loads(sent["messages"][0]["content"]) == ai.model_input(request(), "C")
    assert client.closed and decision.disposition == "accept" and decision.model_id == "claude-opus-5-5"
    for text in (caplog.text, c.dumps(decision), repr(vars(provider)), str(sent["system"]), str(sent["messages"])):
        assert SECRET not in text


def test_the_system_prompt_is_one_cached_block_of_the_same_text(monkeypatch):
    import anthropic

    _Client.made = []
    monkeypatch.setattr(anthropic, "Anthropic", _Client)
    monkeypatch.setenv(ai.KEY_ENV, SECRET)
    ai.AIReasoner(ai.AnthropicProvider()).decide(request(), POLICY, PROMPT, "C", SHA)
    (sent,) = _Client.made[0].requests
    assert sent["system"] == [{"type": "text", "text": ai.system_prompt(PROMPT, POLICY.spec),
                               "cache_control": {"type": "ephemeral"}}]
    # the user message stays plain text after the cached prefix: it differs on every request
    assert isinstance(sent["messages"][0]["content"], str)


def test_the_calls_usage_is_kept_last_and_changes_nothing_else(monkeypatch):
    import anthropic

    monkeypatch.setattr(anthropic, "Anthropic", _Client)
    monkeypatch.setenv(ai.KEY_ENV, SECRET)
    decision = without_block(ai.AIReasoner(ai.AnthropicProvider()).decide(request(), POLICY, PROMPT, "C", SHA))
    usage = decision.reasons[-1]
    assert usage.rule_id == ai.USAGE_RULE_ID
    assert json.loads(usage.text) == {**_Client.usage, "cache": "ephemeral_5m"}  # counts only, no service tier
    without = dataclasses.replace(decision, reasons=decision.reasons[:-1], model_id="model-stub")
    assert without == run(request(), "C", Stub())  # the same decision as a provider that reports no usage
    monkeypatch.setattr(_Client, "usage", None)  # an API reply without usage: kept as unknown counts
    decision = ai.AIReasoner(ai.AnthropicProvider()).decide(request(case_id="case-2"), POLICY, PROMPT, "C", SHA)
    assert json.loads(decision.reasons[-1].text) == {**dict.fromkeys(ai.USAGE_FIELDS), "cache": "ephemeral_5m"}


class UsageStub(Stub):
    def complete(self, system, user):
        got = super().complete(system, user)
        return ai.Reply(got.text, got.stop_reason, {"input_tokens": 1, "output_tokens": 2,
                                                    "cache_creation_input_tokens": 3, "cache_read_input_tokens": 4,
                                                    "cache": "ephemeral_5m"})


@pytest.mark.parametrize("configuration, req, text, stop", [
    ("C", request(), reply("accept"), "end_turn"),
    ("C", request(), "not json", "end_turn"),
    ("C", request(), reply("accept"), "max_tokens"),
    ("D", with_twin(request(), left_tray=False, right_tray=True, rework_tray=True), reply("accept"), "end_turn"),
    ("F", request(), reply("accept"), "end_turn"),
    ("F", request(), reply("spec_unknown"), "end_turn"),
])
def test_on_every_path_with_a_reply_the_usage_is_one_more_reason_at_the_end(configuration, req, text, stop):
    plain = run(req, configuration, Stub(text, stop))
    counted = run(req, configuration, UsageStub(text, stop))
    assert counted.reasons[:-1] == plain.reasons and counted.reasons[-1].rule_id == ai.USAGE_RULE_ID
    assert dataclasses.replace(counted, reasons=plain.reasons) == plain
    assert c.loads_decision(c.dumps(counted)) == counted


def test_no_call_no_usage():
    for req, configuration in ((not_ready(request()), "F"), (blurred(request()), "F"), (request(**UNMEASURED), "C"),
                               (not_ready(request(**UNMEASURED)), "D")):
        decision = run(req, configuration, UsageStub())
        assert ai.USAGE_RULE_ID not in rules_of(decision)
    failed = run(request(), "C", UsageStub(error=RuntimeError("down")))
    assert failed.refusal == "reasoner_invalid" and ai.USAGE_RULE_ID not in rules_of(failed)


def test_without_a_key_the_provider_makes_no_client(monkeypatch):
    import anthropic

    monkeypatch.setattr(anthropic, "Anthropic", lambda **kwargs: pytest.fail("a client was made"))
    with pytest.raises(ai.ProviderError, match="no API key"):
        ai.AnthropicProvider().complete("system", "user")


# ---------------------------------------------------------------- anthropic is optional

def test_anthropic_is_in_the_ai_extra_and_not_a_dependency():
    text = (ROOT / "pyproject.toml").read_text()
    required = text.split("\ndependencies = [", 1)[1].split("\n]", 1)[0]
    assert "anthropic" not in required
    extras = text.split("[project.optional-dependencies]", 1)[1].split("\n[", 1)[0]
    assert 'ai = [\n    "anthropic>=1.0",' in extras
    assert 'pip install -e ".[dev,ai]"' in (ROOT / ".github" / "workflows" / "ci.yml").read_text()


@pytest.fixture
def no_sdk(monkeypatch):
    monkeypatch.setitem(sys.modules, "anthropic", None)  # `import anthropic` raises ImportError


def test_without_the_package_the_reasoner_is_off_and_says_what_to_install(no_sdk, monkeypatch, caplog):
    monkeypatch.setenv(ai.ENABLE_ENV, "1")
    monkeypatch.setenv(ai.KEY_ENV, SECRET)
    with caplog.at_level(logging.DEBUG):
        assert ai.build_reasoner() is None
    assert "pip install -e .[ai]" in ai.off_reason() and "pip install -e .[ai]" in caplog.text
    assert SECRET not in caplog.text + ai.off_reason()


def test_without_the_package_a_direct_call_is_a_clear_refusal(no_sdk, monkeypatch):
    monkeypatch.setenv(ai.KEY_ENV, SECRET)
    decision = run(request(), "C", ai.AnthropicProvider())
    assert decision.refusal == "reasoner_invalid" and "pip install -e .[ai]" in decision.reasons[0].text
    assert SECRET not in c.dumps(decision)


def test_the_viewer_and_the_reasoner_import_without_the_package():
    code = ("import sys; sys.modules['anthropic'] = None\n"
            "import reachy_ai.stereo_app\n"
            "from reachy_ai.reasoner import ai\n"
            "assert ai.build_reasoner() is None and 'pip install -e .[ai]' in ai.off_reason(), ai.off_reason()\n")
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), ai.ENABLE_ENV: "1", ai.KEY_ENV: "not-a-key"}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


def test_the_installed_sdk_takes_the_parameters_the_provider_sends():
    from anthropic.resources.messages import Messages

    assert {"model", "max_tokens", "system", "messages", "output_config"} <= set(
        inspect.signature(Messages.create).parameters)


# ---------------------------------------------------------------- reply checks (owner, 2026-11-30) and re-scoring

def test_five_words_are_a_rationale_and_four_are_not():
    assert ai.validate_reply(reply(rationale="the  part\nlooks fine here")) == ("accept", 0.8)  # words, not spaces
    with pytest.raises(ai.InvalidReply, match="fewer than 5 words"):
        ai.validate_reply(reply(rationale="   the part looks fine  "))


@pytest.mark.parametrize("configuration", ["C", "D"])
def test_cell_not_ready_is_an_answer_where_the_cell_is_not_ready(configuration):
    req = not_ready(request())  # measured, so C and D ask the model
    stub = Stub(reply("cell_not_ready", rationale="the pre-capture report has not passed"))
    decision = run(req, configuration, stub)
    assert len(stub.calls) == 1 and decision_of(decision) == (None, "cell_not_ready", None)
    assert ai.contradiction("cell_not_ready", req) is None
    assert "ready" in ai.contradiction("cell_not_ready", request())


@pytest.mark.parametrize("answer", ai.ANSWERS)
def test_only_cell_not_ready_on_a_ready_cell_is_a_contradiction(answer):
    ready, not_ready_req = request(), not_ready(request())
    assert (ai.contradiction(answer, ready) is not None) == (answer == "cell_not_ready")
    assert ai.contradiction(answer, not_ready_req) is None


def lenient_check(text, request):  # the checks before 2026-11-30: no word count, no contradiction
    data = json.loads(text)
    return data["answer"], float(data["confidence"])


PLACEHOLDER = '{"answer":"cell_not_ready","confidence":0.0,"rationale":"Placeholder."}'


@pytest.mark.parametrize("configuration", ai.AI_CONFIGURATIONS)
def test_rescoring_the_pilots_placeholder_gives_what_decide_now_gives_without_a_call(configuration, monkeypatch):
    req = request()
    with monkeypatch.context() as patch:
        patch.setattr(ai, "check_reply", lenient_check)
        before = run(req, configuration, UsageStub(PLACEHOLDER))
    assert decision_of(before) == (None, "cell_not_ready", None)  # as the re-run recorded it
    stub = UsageStub(PLACEHOLDER)
    now = run(req, configuration, stub)
    stub.calls = []
    rescored = ai.rescore(before, req)
    assert rescored == now and stub.calls == []
    assert decision_of(rescored) == (None, "reasoner_invalid", None) and rescored.destination == "none"
    assert rules_of(rescored) == [ai.AI_RULE_ID, ai.RAW_REPLY_RULE_ID, ai.USAGE_RULE_ID]
    assert "fewer than 5 words" in rescored.reasons[0].text and rescored.reasons[1].text == PLACEHOLDER
    with pytest.raises(ai.InvalidReply, match="contradicts the request"):  # and it fails the other check too
        ai.check_reply(PLACEHOLDER.replace("Placeholder.", "a rationale of five words"), req)
    assert c.loads_decision(c.dumps(rescored)) == rescored


def test_a_rescore_leaves_a_good_reply_a_decision_without_a_call_and_an_invalid_one_alone():
    good = run(request(), "C", Stub(reply("accept")))
    nothing = run(request(**UNMEASURED), "C", Stub())
    invalid = run(request(), "C", Stub("nonsense"))
    e = p.decide(request(), POLICY, "E", SHA)
    for decision, req in ((good, request()), (nothing, request(**UNMEASURED)), (invalid, request()), (e, request())):
        assert ai.rescore(decision, req) is decision
    with pytest.raises(ai.ReasonerError, match="re-scored against"):
        ai.rescore(good, request(count=1))


# ---------------------------------------------------------------- C0, the AI alone (owner, 2026-11-30)

def test_c0_runs_with_its_own_prompt_and_no_other_configuration_does():
    stub = Stub(reply("accept"))
    with pytest.raises(ai.ReasonerError, match="C0 is the AI alone"):
        ai.AIReasoner(stub).decide(request(), POLICY, PROMPT, "C0", SHA)
    for configuration in ("C", "D", "F"):
        with pytest.raises(ai.ReasonerError, match="is C0's prompt"):
            ai.AIReasoner(stub).decide(request(), POLICY, ai.prompt_for("C0"), configuration, SHA)
    assert stub.calls == []  # refused before any call
    decision = run(request(), "C0", stub)
    assert decision.configuration == "C0" and decision.policy.prompt_sha256 == ai.prompt_for("C0").sha256
    assert decision.disposition == "accept" and len(stub.calls) == 1
    system, _ = stub.calls[0]
    assert system == ai.system_prompt(ai.prompt_for("C0"), POLICY.spec)
    assert c.loads_decision(c.dumps(decision)) == decision  # the contract knows C0


def test_c0_has_cs_guards_and_no_twin():
    req = with_twin(request(), right_tray=False)  # a twin that would refuse reject in D
    stub = Stub(reply("reject"))
    decision = run(req, "C0", stub)
    assert decision.disposition == "reject" and rules_of(decision) == ["AI", ai.RAW_REPLY_RULE_ID]  # no twin gate
    assert "twin" not in json.loads(stub.calls[0][1])
    for req, expected in ((request(**UNMEASURED), ("remeasure", None, "reobserve")),
                          (not_ready(request(**UNMEASURED)), (None, "cell_not_ready", None))):
        stub = Stub(reply("accept"))
        assert decision_of(run(req, "C0", stub)) == expected and stub.calls == []  # no call
    for text in ('{"answer":"cell_not_ready","confidence":0.0,"rationale":"Placeholder."}',
                 reply("cell_not_ready", rationale="the cell does not look ready to me")):
        assert run(request(), "C0", Stub(text)).refusal == "reasoner_invalid"  # the reply checks


# ---------------------------------------------------------------- the specification block (owner, 2026-12-01)

def block_reasons(decision):
    return [r for r in decision.reasons if r.rule_id == ai.SPEC_BLOCK_RULE_ID]


def test_every_call_records_its_spec_block_and_no_call_records_none():
    called = [(request(), "C", Stub(reply("accept"))), (request(), "C0", Stub("nonsense")),
              (request(), "D", UsageStub(reply("reject"))), (request(), "C", Stub(error=TimeoutError()))]
    for req, configuration, stub in called:
        decision = ai.AIReasoner(stub).decide(req, POLICY, prompt_of(configuration), configuration, SHA)
        assert len(stub.calls) == 1 and block_reasons(decision) == [BLOCK_REASON]
        assert stub.calls[0][0].endswith(BLOCK.text)  # the block sent is the block recorded
        assert c.loads_decision(c.dumps(decision)) == decision
    for req, configuration in ((not_ready(request()), "F"), (blurred(request()), "F"),
                               (request(**UNMEASURED), "C0"), (not_ready(request(**UNMEASURED)), "C0")):
        stub = Stub()
        decision = ai.AIReasoner(stub).decide(req, POLICY, prompt_of(configuration), configuration, SHA)
        assert stub.calls == [] and block_reasons(decision) == []


def test_the_record_comes_before_the_usage_and_a_viewer_does_not_show_it():
    decision = ai.AIReasoner(UsageStub(reply("accept"))).decide(request(), POLICY, PROMPT, "C", SHA)
    assert [r.rule_id for r in decision.reasons][-2:] == [ai.SPEC_BLOCK_RULE_ID, ai.USAGE_RULE_ID]
    assert ai.SPEC_BLOCK_RULE_ID in ai.METADATA_RULE_IDS


def test_the_earlier_block_can_still_be_run_and_is_recorded_as_such():
    stub = Stub(reply("accept"))
    decision = ai.AIReasoner(stub, "spec_block_v1").decide(request(), POLICY, PROMPT, "C", SHA)
    v1 = ai.spec_block(POLICY.spec, "spec_block_v1")
    assert stub.calls[0][0] == f"{PROMPT.text.rstrip()}\n\n## Specification\n\n{v1.text}"
    assert json.loads(block_reasons(decision)[0].text) == {"version": "spec_block_v1", "sha256": v1.sha256}
    with pytest.raises(ai.ReasonerError, match="spec_block_v9"):
        ai.AIReasoner(stub, "spec_block_v9")


def test_a_rescore_keeps_the_spec_block_record():
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ai, "check_reply", lenient_check)
        before = ai.AIReasoner(UsageStub(PLACEHOLDER)).decide(request(), POLICY, PROMPT, "C", SHA)
    rescored = ai.rescore(before, request())
    assert rescored.refusal == "reasoner_invalid"
    assert [r.rule_id for r in rescored.reasons] == [ai.AI_RULE_ID, ai.RAW_REPLY_RULE_ID, ai.SPEC_BLOCK_RULE_ID,
                                                     ai.USAGE_RULE_ID]
    assert rescored.reasons[2:] == before.reasons[-2:]
