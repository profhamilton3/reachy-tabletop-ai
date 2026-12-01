"""#83: the reasoner prompts. prompt_v2 (the default) names only fields of the contract and the specification, states
the reply schema exactly, and carries no case-specific wording. Both versions are pinned by hash. Offline."""
import hashlib
import json
import re
from pathlib import Path

from reachy_ai.reasoner import ai
from reachy_ai.reasoner import contract as c
from reachy_ai.reasoner import policy as p

ROOT = Path(__file__).resolve().parents[1]
POLICY_DIR = ROOT / "config" / "disposition"
FIXTURES = ROOT / "tests" / "fixtures" / "disposition" / "valid" / "request"
POLICY = p.load_policy()

#: A decision records the prompt's hash, so a committed prompt never changes: a change is a new version.
PINNED = {
    "prompt_v1.md": "33325763ea98952ee25638566c5a018ac3c609489ef57a00bb08b4c01e0a3a77",
    "prompt_v2.md": "4fa6cffdbf8181ac8bfed8e4c1c86bc63a0a443f6f5503f3e327b1e7bd7e673e",
    "prompt_c0.md": "d74a478adf2ab4b71de66a3efdbacf8e3d28a1e74acb64ab30440b9de5819217",  # C0, the AI alone
}

V2 = (POLICY_DIR / "prompt_v2.md").read_text(encoding="utf-8")
FENCE = re.compile(r"```json\n(.*?)\n```", re.S)


def prose(text):
    """The prompt without its fenced blocks."""
    return FENCE.sub("", text)


def keys(value):
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from keys(inner)


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for inner in value.values():
            yield from strings(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from strings(inner)


def model_inputs():
    """What the model is shown, under every AI configuration, for every committed fixture request."""
    for path in sorted(FIXTURES.glob("*.json")):
        request = c.loads_request(path.read_text())
        for configuration in ai.AI_CONFIGURATIONS:
            yield ai.model_input(request, configuration)


def spec_document():
    return json.loads(ai.system_prompt(ai.load_prompt(), POLICY.spec).split("## Specification\n", 1)[1])


def contract_and_spec_names():
    names = set()
    for document in model_inputs():
        names |= set(keys(document))
    names |= {"value", "bound", "twin", "path_feasibility"}  # a measurement's fields; the twin block of D and F
    names |= set(c.SUFFICIENCY_FLAGS) | set(c.KINDS) | set(c.HOLE_STATES) | set(c.ORIENTATIONS)
    names |= set(c.PLACE_DESTINATIONS)
    spec = spec_document()
    names |= set(keys(spec)) | {s for s in strings(spec) if not s.startswith("PART")}
    names |= set(ai.ANSWERS) | set(ai.REPLY_SCHEMA["required"])
    return names


def test_committed_prompts_are_pinned_by_hash():
    for name, digest in PINNED.items():
        assert hashlib.sha256((POLICY_DIR / name).read_bytes()).hexdigest() == digest, name
    assert ai.PROMPT_FILE == "prompt_v2.md"
    assert ai.load_prompt().sha256 == PINNED["prompt_v2.md"]
    assert ai.load_prompt(prompt_file="prompt_v1.md").sha256 == PINNED["prompt_v1.md"]
    assert {path.name for path in POLICY_DIR.glob("prompt_*.md")} == set(PINNED)
    assert ai.C0_PROMPT_FILE == "prompt_c0.md"
    assert ai.prompt_for("C0").sha256 == PINNED["prompt_c0.md"]
    assert {ai.prompt_for(k).sha256 for k in ("C", "D", "F")} == {PINNED["prompt_v2.md"]}


def test_the_prompt_names_only_contract_and_spec_fields():
    named = set(re.findall(r"`([^`\n]+)`", prose(V2)))
    unknown = named - contract_and_spec_names()
    assert not unknown, f"prompt_v2 names fields that are not in the contract or the spec: {sorted(unknown)}"


def test_the_prompt_describes_every_field_the_model_is_shown():
    named = set(re.findall(r"`([^`\n]+)`", prose(V2)))
    shown = set()
    for document in model_inputs():
        shown |= set(keys(document))
    shown |= set(c.SUFFICIENCY_FLAGS) | {"value", "bound", "twin", "path_feasibility"}
    tolerances = set(spec_document()["tolerances_mm"]) | {"approved_rework_operation"}
    assert shown - named == set(), sorted(shown - named)
    assert tolerances - named == set(), sorted(tolerances - named)


def test_the_reply_schema_is_stated_exactly():
    (block,) = FENCE.findall(V2)
    assert json.loads(block) == ai.REPLY_SCHEMA
    assert json.loads(block)["properties"]["answer"]["enum"] == list(ai.ANSWERS)
    assert "reasoner_invalid" not in V2  # the module's refusal, never the model's


def test_the_prompt_has_no_case_specific_wording():
    text = prose(V2)
    split = POLICY.split
    banned = [design.design for design in POLICY.spec.designs]
    banned += [entry["id"] for entry in split.development + split.held_out]
    banned += ["held_out", "held-out", "held out", "split", "case_id", "instance", "lot", "scene", "pool",
               "configuration", "rules_v", "spec_v", "Willis", "Siva", "Terrance"]
    found = [word for word in banned if re.search(rf"\b{re.escape(word)}\b", text, re.I)]
    assert not found, found
    assert not re.search(r"\bPART\d", text)
    assert not re.search(r"\bR\d+\b", text), "rule ids belong to the rules file, not the prompt"
    # Every threshold comes from the appended specification: no number of the prompt's own beyond step numbers
    # and the confidence range.
    assert not re.search(r"\d\.\d|\d{2,}", text)


def test_the_prompt_names_every_answer_and_the_expected_design_is_only_a_check():
    for answer in ai.ANSWERS:
        assert f"`{answer}`" in V2, answer
    assert "consistency check and never the answer" in V2
    assert "Decide only from the observation" in V2


# ---------------------------------------------------------------- prompt_c0: configuration C0, the AI alone

C0_TEXT = (POLICY_DIR / "prompt_c0.md").read_text(encoding="utf-8")


def test_c0s_prompt_states_the_reply_schema_exactly_and_names_every_answer():
    (block,) = FENCE.findall(C0_TEXT)
    assert json.loads(block) == ai.REPLY_SCHEMA
    for answer in ai.ANSWERS:  # remeasure and every refusal stay answers the model may give
        assert f"`{answer}`" in prose(C0_TEXT), answer
    assert "reasoner_invalid" not in C0_TEXT


def test_c0s_prompt_names_only_contract_and_spec_fields_and_describes_what_c0_is_shown():
    named = set(re.findall(r"`([^`\n]+)`", prose(C0_TEXT)))
    unknown = named - contract_and_spec_names()
    assert not unknown, sorted(unknown)
    shown = set()
    for path in sorted(FIXTURES.glob("*.json")):
        shown |= set(keys(ai.model_input(c.loads_request(path.read_text()), "C0")))
    assert "twin" not in shown  # C0, like C, has no twin block
    shown |= set(c.SUFFICIENCY_FLAGS) | {"value", "bound"}
    assert shown - named == set(), sorted(shown - named)
    spec = spec_document()
    assert set(spec["tolerances_mm"]) | {"approved_rework_operation", "disposition"} <= named


def test_c0s_prompt_has_no_abstention_measurement_or_e_rules():
    text = prose(C0_TEXT)
    rules = ["if", "unless", "unsure", "commit", "consistency", "cost", "costs", "rule", "rules", "must", "do not",
             "step", "first", "nominal", "interval", "straddle", "decide only", "how to decide"]
    found = [word for word in rules if re.search(rf"\b{re.escape(word)}\b", text, re.I)]
    assert not found, found
    assert not re.search(r"\d\.\d|\d{2,}", text)  # no threshold of its own: the specification follows
    assert not re.search(r"\bR\d+\b|\bPART\d", text)
    for phrase in ("consistency check and never the answer", "Decide only from the observation"):  # v2's rules
        assert phrase not in C0_TEXT
    split = POLICY.split
    banned = [entry["id"] for entry in split.development + split.held_out]
    banned += ["held_out", "held-out", "held out", "case_id", "instance", "lot", "scene", "pool", "configuration",
               "rules_v", "spec_v", "Willis", "Siva", "Terrance"]
    assert not [w for w in banned if re.search(rf"\b{re.escape(w)}\b", text, re.I)]


def test_c0_and_c_get_the_same_specification_block_and_differ_only_in_the_prompt_file():
    c0 = ai.system_prompt(ai.prompt_for("C0"), POLICY.spec)
    c_ = ai.system_prompt(ai.prompt_for("C"), POLICY.spec)
    assert c0.split("## Specification\n", 1)[1] == c_.split("## Specification\n", 1)[1]
    assert c0.startswith(C0_TEXT.rstrip()) and c_.startswith(V2.rstrip())


# ---------------------------------------------------------------- the specification block (owner, 2026-12-01)

#: A decision records its spec block's hash, so a block never changes for spec_v2: a change is a new version. v1 is
#: the block of every run before spec_block_v2.
PINNED_BLOCKS = {
    "spec_block_v1": "00a335289a8afa45a54171f478649f4bee8d296ca11d6bb98feade4c53bbef7b",
    "spec_block_v2": "963973c007bf246923b5c94048d06fa4e15e8c508946bd0067a409d468669b42",
}


def test_spec_blocks_are_pinned_by_hash_and_v2_is_the_default():
    assert POLICY.spec.version == "spec_v2"
    for version, digest in PINNED_BLOCKS.items():
        block = ai.spec_block(POLICY.spec, version)
        assert (block.version, block.sha256) == (version, digest)
        assert block.sha256 == hashlib.sha256(block.text.encode("utf-8")).hexdigest()
    assert ai.SPEC_BLOCK == "spec_block_v2" and ai.SPEC_BLOCKS == tuple(PINNED_BLOCKS)
    assert ai.system_prompt(ai.load_prompt(), POLICY.spec).endswith(ai.spec_block(POLICY.spec, "spec_block_v2").text)


def test_v2_is_v1_and_the_specs_own_meaning_of_its_outputs():
    v1 = json.loads(ai.spec_block(POLICY.spec, "spec_block_v1").text)
    v2 = json.loads(ai.spec_block(POLICY.spec, "spec_block_v2").text)
    authority = POLICY.spec.authority
    assert {k: v for k, v in v2.items() if k != "authority"} == v1 and "authority" not in v1
    assert set(v2["authority"]) == {"provisional", "roles", "dispositions", "refusals"}
    assert v2["authority"]["dispositions"] == authority["dispositions"]  # as spec_v2 writes them
    assert v2["authority"]["refusals"] == authority["refusals"]
    assert v2["authority"]["dispositions"]["rework"].startswith("Rework recommended.")
    assert v2["authority"]["roles"]["system"] == authority["roles"]["system"]
    assert set(v2["authority"]["roles"]) == set(authority["roles"])


def test_no_names_and_no_scoring_costs_reach_the_model():
    text = ai.spec_block(POLICY.spec, "spec_block_v2").text
    for name in ("Siva", "Terrance", "Willis", "TBD"):
        assert name in json.dumps(POLICY.spec.authority) and name not in text
    for cost in set(POLICY.spec.authority["scoring_costs"]) - {"provisional"}:
        assert cost not in text
    assert "scoring_costs" not in text


def test_a_role_whose_text_changed_or_is_new_is_refused_until_reviewed_for_names():
    import dataclasses

    import pytest

    roles = POLICY.spec.authority["roles"]
    for changed in ({**roles, "operator": "Alex runs the cell."}, {**roles, "auditor": "Sam checks."}):
        spec = dataclasses.replace(POLICY.spec, authority={**POLICY.spec.authority, "roles": changed})
        with pytest.raises(p.PolicyError, match="review it for names"):
            ai.spec_block(spec, "spec_block_v2")
        assert ai.spec_block(spec, "spec_block_v1").sha256 == PINNED_BLOCKS["spec_block_v1"]  # v1 has no roles
    with pytest.raises(ai.ReasonerError, match="spec_block_v9"):
        ai.spec_block(POLICY.spec, "spec_block_v9")


def test_c0_still_gets_no_abstention_or_measurement_rule_from_the_spec_block():
    """The meanings say what an output is, not when to give it: no threshold, no rule id, no rules-file wording."""
    text = ai.spec_block(POLICY.spec, "spec_block_v2").text
    authority = json.loads(text)["authority"]
    prose_ = " ".join(strings(authority))
    assert not re.search(r"\bR\d+\b|\d\.\d|\d{2,}|max_reobservations|rules_v", prose_)
    for phrase in ("consistency check and never the answer", "Decide only from the observation"):
        assert phrase not in text
