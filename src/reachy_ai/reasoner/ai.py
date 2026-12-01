"""The AI reasoner: configurations C0, C, D and F (#83, part of #80).

C0 is the AI alone (owner, 2026-11-30): prompt_c0, which gives the task, the observation fields, the answer words and
the reply schema, and no abstention, measurement or E rules; the specification is appended as for every prompt. C is
the AI given the spec and the rules in prose (prompt_v2). D is C with the twin's feasibility block. F is D with
configuration E run first: E's refusal and E's remeasure stand without a call, so F never commits when E does not.
C0 has the same harness as C: the guards below (nothing measured, the cell not ready, the reply checks) and no twin.
C0 is run with prompt_c0 and nothing else, and no other configuration with prompt_c0 (prompt_for(); decide() refuses
a mismatch before any call), so a decision's configuration says which prompt it was made from.

EVENT-LEVEL ONLY: ONE CALL PER OBSERVATION, AT MOST 3 PER CASE
One API call for one observation (request) under one configuration, whatever came back: never per frame and never
retried (CLAUDE.md; #80 gate 6). A re-observation is a new request with reobservation_count + 1. A case has at most
the first look and the rules' max_reobservations (2: three calls) under one configuration, the limit E has (owner,
2026-11-27). So an AI `remeasure` has the route "reobserve" while reobservation_count is below that limit, and
"refer" after it. The cap counts decisions, not the requests' own counts, and includes the decisions below that made
no call, so it can only be stricter than three calls. A repeated trial needs a new case_id. `decide_once()` enforces
both limits against the DecisionStore and is the way to call from an application.

NOTHING MEASURED, NO CALL: A RE-LOOK (owner, 2026-11-30)
With no measured height, width, hole state or orientation there is nothing for the AI to judge, and it never decides
from the expected design or the kind alone. So no call is made: the decision is remeasure with the reason "no
observation measurements", routed as E routes a remeasure (reobserve while reobservation_count is below
max_reobservations, refer after). This is a deterministic guard, the same for C, D and F; in F, E (run first)
already asks to remeasure, so F is E's decision. One exception keeps the guard from ever acting on a cell that is not
ready (a re-look moves the head): with health.cell_ready false the decision is the refusal cell_not_ready, still
without a call (owner, 2026-11-30).

OFF BY DEFAULT, on the pattern of reachy-1-2-sim web/panel_language.py
With REACHY_AI_REASONER unset there is no reasoner and nothing leaves the machine. The anthropic package is optional
(pip install -e .[ai]) and imported only for a call; without it the reasoner is off and says so. The key is read from
ANTHROPIC_API_KEY at call time and held in a local: it is never logged, stored, returned or put in a decision. A
failure is logged as its class and HTTP status only, never its message or body, which can carry a host or a header.

THE REPLY IS TREATED AS HOSTILE
It must be exactly {answer, confidence, rationale}, with `answer` one of ANSWERS, `confidence` in [0, 1] and a
rationale of at least MIN_RATIONALE_WORDS words, and it must not contradict the request it answers (contradiction():
cell_not_ready while the request's health says the cell is ready; owner, 2026-11-30). Anything else, a truncated or
declined reply, and a failed call are the refusal reasoner_invalid, never a guessed disposition. rescore() applies
today's checks to a stored decision's kept reply, without a call.
No field can carry motion or a joint value. Every reason a decision shows is written by this module. The model's own
words are kept only in the raw reply, which travels in the decision as the reason RAW_REPLY_RULE_ID, so that it
reaches the DecisionStore (and its CSV) unchanged. A viewer must not show that reason as the system's.

WHAT THE MODEL SEES (model_input)
Health, the expected design, the look count and the observation E reads; in D and F also the twin's path
feasibility. Never the case, instance, lot, request or bundle names (an instance name states the design), the split,
the input source or the injected degradation names.

F, precisely (owner, 2026-11-30)
E runs first. If E refuses, F is that refusal and no call is made. If E asks to remeasure (route reobserve or refer),
F is E's decision, with its route and reasons, and no call is made: the model's answer could not change it, so F never
commits when E does not. Only when E commits is the AI asked (unless nothing was measured, above); F is then the AI's
answer: E's own disposition never replaces it, and a disagreement between two committed dispositions is not a veto. A
call that gives no usable answer is reasoner_invalid. In D and F, E's twin gate (R9) checks the AI's destination.

The prompt is config/disposition/prompt_v*.md followed by the specification block (spec_block()); prompt_v2 by
default (docs/REASONER_PROMPT.md). spec_block_v2, the default (owner, 2026-12-01), gives the designs and tolerances
and the spec's own meaning of the dispositions and refusals and its authority roles, without people's names or the
scoring costs; spec_block_v1, every run before it, gave the designs and tolerances only. Each decision that made a
call records its block's version and hash (SPEC_BLOCK_RULE_ID). The prompt is not tuned on any case, and may not be
until the split is frozen (#80 gate 1).

PROMPT CACHING (owner, 2026-11-29)
The system prompt is the same bytes for every request, so it is sent as one text block marked for the API's prompt
cache (5-minute entry). The model reads the same prompt either way: caching changes the price of a call, never what is
sent or decided. What a call used comes back in the reply's usage and is kept with the decision as the reason
USAGE_RULE_ID, a JSON object of token counts (input, output, cache write, cache read). The disposition_decision.v1
contract has no metadata field, so the usage travels as a reason, like the raw reply. Like the raw reply it is
written by this module, it is not a reason for the decision, and a viewer does not show it as one (METADATA_RULE_IDS).
A provider that reports no usage, such as a test stub, adds no such reason.

No motion and no SDK. The only network use is AnthropicProvider.complete().
"""
from __future__ import annotations

import dataclasses
import hashlib
import importlib.util
import json
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

from reachy_ai.reasoner import contract as c
from reachy_ai.reasoner import policy as p
from reachy_ai.reasoner.store import DecisionStore

LOG = logging.getLogger(__name__)

AI_CONFIGURATIONS = ("C0", "C", "D", "F")
#: The configurations that see the twin's feasibility block and whose destination E's twin gate checks.
TWIN_CONFIGURATIONS = ("D", "F")
#: The default prompt (#83, Opus review 2026-11-29). prompt_v1.md stays unchanged, so the decisions made with it
#: keep a hash that resolves.
PROMPT_FILE = "prompt_v2.md"
#: C0's prompt, the AI alone (owner, 2026-11-30). Only C0 uses it.
C0_PROMPT_FILE = "prompt_c0.md"
C0 = "C0"
#: The specification block after the prompt (spec_block()). Every run up to 9ba2ec8 used v1; v2 is the default
#: from the owner decision of 2026-12-01, and a decision records the block it was made with (SPEC_BLOCK_RULE_ID).
SPEC_BLOCK_V1 = "spec_block_v1"
SPEC_BLOCK_V2 = "spec_block_v2"
SPEC_BLOCKS = (SPEC_BLOCK_V1, SPEC_BLOCK_V2)
SPEC_BLOCK = SPEC_BLOCK_V2
#: The spec's authority roles in v2 (owner, 2026-12-01: no people's names go to the API). Per role: the opening
#: that names people, as spec_v2 writes it, and the role words sent instead; None for a role that names nobody.
ROLE_WORDS = {
    "system": (None, None),
    "operator": ("Siva on the robot, Terrance in the sim.", "The person at the cell, on the robot or in the sim."),
    "quality_authority": ("Willis, provisional.", "Provisional."),
}

ENABLE_ENV = "REACHY_AI_REASONER"
MODEL_ENV = "REACHY_AI_REASONER_MODEL"
KEY_ENV = "ANTHROPIC_API_KEY"
DEFAULT_MODEL = "claude-opus-5-5"
EFFORT = "medium"
#: Thinking spends this budget before any text, so a tight cap gives an empty reply, not a short one.
MAX_TOKENS = 16000
DEFAULT_TIMEOUT_S = 90.0
SDK_MISSING = "the anthropic package is not installed: pip install -e .[ai]"

#: What the model may answer. reasoner_invalid is this module's refusal, never the model's.
REFUSAL_ANSWERS = tuple(r for r in c.REFUSALS if r != "reasoner_invalid")
ANSWERS = c.DISPOSITIONS + REFUSAL_ANSWERS
#: A disposition that sends the part somewhere. F's veto and the twin gate look at these.
COMMITTING = ("accept", "reject", "rework")

REPLY_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string", "enum": list(ANSWERS)},
        "confidence": {"type": "number"},
        "rationale": {"type": "string"},
    },
    "required": ["answer", "confidence", "rationale"],
    "additionalProperties": False,
}

AI_RULE_ID = "AI"
#: The deterministic re-look when nothing was measured (no call).
NO_MEASUREMENT_RULE_ID = "AI_NO_MEASUREMENT"
NO_MEASUREMENT_WHY = "no observation measurements"
RAW_REPLY_RULE_ID = "AI_REPLY"
#: The call's token and cache use, as JSON (USAGE_FIELDS, and the cache entry asked for).
USAGE_RULE_ID = "AI_USAGE"
#: The specification block the call was made with, as JSON {"version", "sha256"} (owner, 2026-12-01). Kept with
#: every decision that made a call; a decision without it was made before spec_block_v2, with spec_block_v1.
SPEC_BLOCK_RULE_ID = "AI_SPEC_BLOCK"
#: Reasons that are the decision's record, not reasons for it: a viewer does not show them as the system's.
METADATA_RULE_IDS = (RAW_REPLY_RULE_ID, USAGE_RULE_ID, SPEC_BLOCK_RULE_ID)
EMPTY_REPLY = "(empty reply)"
#: A rationale with fewer words is no rationale (owner, 2026-11-30: the pilot's "Placeholder.").
MIN_RATIONALE_WORDS = 5
#: The system prompt's cache entry: the API's default 5-minute one. A pilot's calls come one after another, well
#: inside it.
CACHE_CONTROL = {"type": "ephemeral"}
CACHE_ENTRY = "ephemeral_5m"
#: What the usage reason keeps from the API's usage, all token counts. input_tokens is the uncached part only.
USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


class ReasonerError(RuntimeError):
    """The reasoner cannot be run as asked. No call was made and nothing was recorded."""


class AlreadyCalled(ReasonerError):
    """No further call: this observation has had its one call under this configuration, or the case has had its cap."""


class ProviderError(RuntimeError):
    """No reply. The message is written here, so it is safe to log and to keep."""


class InvalidReply(ValueError):
    """A reply that cannot be used. The message never quotes the reply."""


# ---------------------------------------------------------------- the prompt and what the model sees

@dataclass(frozen=True)
class Prompt:
    version: str
    text: str
    sha256: str


def load_prompt(directory: Path | str = p.POLICY_DIR, prompt_file: str = PROMPT_FILE) -> Prompt:
    """The prompt file, with the SHA-256 of the exact bytes read."""
    path = Path(directory) / prompt_file
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise p.PolicyError(f"{prompt_file}: {exc}") from exc
    if not text.strip():
        raise p.PolicyError(f"{prompt_file}: the prompt is empty")
    return Prompt(version=path.stem, text=text, sha256=hashlib.sha256(raw).hexdigest())


def prompt_for(configuration: str, directory: Path | str = p.POLICY_DIR) -> Prompt:
    """The prompt a configuration runs with by default: prompt_c0 for C0, else PROMPT_FILE."""
    return load_prompt(directory, C0_PROMPT_FILE if configuration == C0 else PROMPT_FILE)


def check_prompt(configuration: str, prompt: Prompt) -> None:
    """ReasonerError unless C0 runs with prompt_c0 and every other configuration without it."""
    c0_prompt = Path(C0_PROMPT_FILE).stem
    if configuration == C0 and prompt.version != c0_prompt:
        raise ReasonerError(f"C0 is the AI alone and runs with {C0_PROMPT_FILE}, not {prompt.version}")
    if configuration != C0 and prompt.version == c0_prompt:
        raise ReasonerError(f"{C0_PROMPT_FILE} is C0's prompt: configuration {configuration} cannot run with it")


@dataclass(frozen=True)
class SpecBlock:
    """The specification as the model sees it: a version of this module's block, its text and the text's SHA-256."""
    version: str
    text: str
    sha256: str


def _role_words(role: str, text: str) -> str:
    """A role's text with people's names replaced by role words. PolicyError if a role this module knows no longer
    reads as reviewed, or a role is new: its text is checked for names before it is sent."""
    if role not in ROLE_WORDS:
        raise p.PolicyError(f"authority role {role!r} is new: review it for names before it goes to the model")
    named, words = ROLE_WORDS[role]
    if named is None:
        return text
    if not text.startswith(named):
        raise p.PolicyError(f"authority role {role!r} has changed: review it for names before it goes to the model")
    return words + text[len(named):]


def spec_block(spec: p.Spec, version: str = SPEC_BLOCK) -> SpecBlock:
    """The specification block of SPEC_BLOCKS that follows every prompt (the spec file has its own hash).
    spec_block_v1: the designs, the tolerances and approved_rework_operation. spec_block_v2 (owner, 2026-12-01): v1
    and the spec's own meaning of its outputs, from its authority section: the dispositions, the refusals and the
    roles, with people's names replaced by role words (ROLE_WORDS). Left out of both: the scoring costs, the quality
    authority's name and the rules file, so C0 still has no abstention or measurement rule."""
    if version not in SPEC_BLOCKS:
        raise ReasonerError(f"spec block {version!r} is not one of {', '.join(SPEC_BLOCKS)}")
    document = {
        "version": spec.version,
        "provisional": spec.provisional,
        "designs": [dataclasses.asdict(design) for design in spec.designs],
        "tolerances_mm": {name: getattr(spec, name) for name in p.TOLERANCES},
        "approved_rework_operation": spec.approved_rework_operation,
    }
    if version == SPEC_BLOCK_V2:
        authority = spec.authority
        document["authority"] = {
            "provisional": authority["provisional"],
            "roles": {role: _role_words(role, text) for role, text in authority["roles"].items()},
            "dispositions": authority["dispositions"],
            "refusals": authority["refusals"],
        }
    text = json.dumps(document, indent=2) + "\n"
    return SpecBlock(version=version, text=text, sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())


def system_prompt(prompt: Prompt, spec: p.Spec, block: str = SPEC_BLOCK) -> str:
    """The prompt file, then the specification block (spec_block()). The same block follows every prompt, so C0 and
    C differ only in the prompt file."""
    return f"{prompt.text.rstrip()}\n\n## Specification\n\n{spec_block(spec, block).text}"


def model_input(request: c.Request, configuration: str) -> dict:
    """The user message, as data. Only what is listed here reaches the model."""
    observation = request.observation.to_dict()
    report = request.health.precapture
    document = {
        "health": {"cell_ready": request.health.cell_ready, "precapture_report": report is not None,
                   "failed_checks": [] if report is None else list(report.failed)},
        "expected_design_id": request.case.expected_design_id,
        "reobservation_count": request.reobservation_count,
        "observation": {name: observation[name] for name in
                        ("kind", "height_mm", "width_mm", "hole", "orientation", "sufficiency")},
    }
    if configuration in TWIN_CONFIGURATIONS:
        feasibility = None if request.twin is None else request.twin.to_dict()["path_feasibility"]
        document["twin"] = None if request.twin is None else {"path_feasibility": feasibility}
    return document


# ---------------------------------------------------------------- the reply

def _no_duplicates(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise InvalidReply("a key is repeated")
    return out


def _no_constant(name):
    raise InvalidReply("NaN or infinity")


def validate_reply(text: str) -> tuple[str, float]:
    """(answer, confidence) from the reply text, or InvalidReply."""
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except InvalidReply:
        raise
    except (ValueError, RecursionError) as exc:
        raise InvalidReply("not a JSON object") from exc
    if not isinstance(data, dict):
        raise InvalidReply("not a JSON object")
    if set(data) != set(REPLY_SCHEMA["required"]):
        raise InvalidReply("the fields are not exactly answer, confidence and rationale")
    answer, confidence, rationale = data["answer"], data["confidence"], data["rationale"]
    if not isinstance(answer, str) or answer not in ANSWERS:
        raise InvalidReply("the answer is not one of the allowed words")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
        raise InvalidReply("the confidence is not a number from 0 to 1")
    if not isinstance(rationale, str):
        raise InvalidReply("the rationale is not text")
    if len(rationale.split()) < MIN_RATIONALE_WORDS:
        raise InvalidReply(f"the rationale has fewer than {MIN_RATIONALE_WORDS} words")
    return answer, float(confidence)


def contradiction(answer: str, request: c.Request) -> str | None:
    """Why the answer contradicts the request it answers, or None. Only what the request itself settles is checked:
    the model's judgements of the part are not second-guessed here."""
    if answer == "cell_not_ready" and request.health.cell_ready:
        return "cell_not_ready, but the request's health says the cell is ready"
    return None


def check_reply(text: str, request: c.Request) -> tuple[str, float]:
    """(answer, confidence) from a reply to `request`, or InvalidReply: validate_reply(), then contradiction()."""
    answer, confidence = validate_reply(text)
    why = contradiction(answer, request)
    if why is not None:
        raise InvalidReply(f"it contradicts the request: {why}")
    return answer, confidence


# ---------------------------------------------------------------- the provider

@dataclass(frozen=True)
class Reply:
    text: str
    stop_reason: str | None
    #: The call's token and cache use (USAGE_FIELDS, plus "cache"), or None when the provider does not report it.
    usage: dict | None = None


def usage_of(response, cache: str | None) -> dict:
    """USAGE_FIELDS from an API response's usage, a missing or non-integer count as None, and the cache entry asked
    for. Counts only: nothing here can carry a key or a host."""
    usage = getattr(response, "usage", None)
    out = {}
    for name in USAGE_FIELDS:
        value = getattr(usage, name, None)
        out[name] = value if isinstance(value, int) and not isinstance(value, bool) else None
    out["cache"] = cache
    return out


def usage_reason(usage: dict) -> c.Reason:
    return c.Reason(USAGE_RULE_ID, json.dumps(usage, sort_keys=True, allow_nan=False))


class Provider:
    """Something that sends one message and returns one reply. Tests use a stub; CI has no network."""

    model: str

    def complete(self, system: str, user: str) -> Reply:
        raise NotImplementedError


class AnthropicProvider(Provider):
    """The Messages API through the Anthropic SDK. One HTTP request per call: SDK retries are off. No
    fallback model: a configuration is measured on the model it names, and a declined request is
    reasoner_invalid. The system prompt is one text block marked for the prompt cache (CACHE_CONTROL)."""

    def __init__(self, model: str = "", timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        self.model = model or os.environ.get(MODEL_ENV, "") or DEFAULT_MODEL
        self.timeout_s = timeout_s

    def complete(self, system: str, user: str) -> Reply:
        key = os.environ.get(KEY_ENV, "")  # a local only: never an attribute, which a repr or traceback could show
        if not key:
            raise ProviderError("no API key in the environment")
        try:
            import anthropic
        except ImportError:
            raise ProviderError(SDK_MISSING) from None

        with anthropic.Anthropic(api_key=key, max_retries=0, timeout=self.timeout_s) as client:
            response = client.messages.create(
                model=self.model, max_tokens=MAX_TOKENS,
                system=[{"type": "text", "text": system, "cache_control": dict(CACHE_CONTROL)}],
                messages=[{"role": "user", "content": user}],
                output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": REPLY_SCHEMA}})
        text = "".join(block.text for block in response.content if block.type == "text")
        return Reply(text=text, stop_reason=response.stop_reason, usage=usage_of(response, CACHE_ENTRY))


def _failure_label(exc: BaseException) -> str:
    """The class and, for an HTTP error, the status. Never the message or the body."""
    if isinstance(exc, ProviderError):
        return str(exc)
    status = getattr(exc, "status_code", None)
    return f"{type(exc).__name__} {status}" if isinstance(status, int) else type(exc).__name__


# ---------------------------------------------------------------- the reasoner

class AIReasoner:
    def __init__(self, provider: Provider, spec_block_version: str = SPEC_BLOCK) -> None:
        if spec_block_version not in SPEC_BLOCKS:
            raise ReasonerError(f"spec block {spec_block_version!r} is not one of {', '.join(SPEC_BLOCKS)}")
        self.provider = provider
        self.spec_block_version = spec_block_version
        self.lock = threading.RLock()
        # (case_id, configuration) -> request_ids. Covers a call whose decision could not then be stored.
        self._called: dict[tuple[str, str], set[str]] = {}

    @property
    def model(self) -> str:
        return self.provider.model

    def decide(self, request: c.Request, policy: p.Policy, prompt: Prompt, configuration: str,
               code_sha: str, recorded: frozenset[str] = frozenset()) -> c.Decision:
        """One decision, with at most one API call. AlreadyCalled for a second decision on the request under this
        configuration, or for one past the case's cap. `recorded` holds the request_ids of the case's decisions
        under the configuration that are already stored. Applications use decide_once(), which supplies them."""
        if configuration not in AI_CONFIGURATIONS:
            raise ReasonerError(f"configuration {configuration!r} is not an AI configuration "
                                f"({', '.join(AI_CONFIGURATIONS)})")
        check_prompt(configuration, prompt)
        claim = (request.case.case_id, configuration)
        with self.lock:
            _check_unspent(request, configuration, self._called.get(claim, set()) | recorded,
                           1 + policy.rules.max_reobservations)
            veto = p.decide(request, policy, "E", code_sha) if configuration == "F" else None
            # built before the claim: an error up to here has spent nothing
            block = spec_block(policy.spec, self.spec_block_version)
            system = system_prompt(prompt, policy.spec, block.version)
            user = json.dumps(model_input(request, configuration), sort_keys=True, allow_nan=False)
            hashes = dataclasses.replace(policy.hashes(), prompt_sha256=prompt.sha256)
            self._called.setdefault(claim, set()).add(request.request_id)

        # the call's record: the spec block, then the usage once there is a reply; kept last, whatever is decided
        record: list[c.Reason] = []

        def decision(disposition, refusal, reasons, confidence=None, route=None):
            return c.Decision(
                request_id=request.request_id, configuration=configuration, disposition=disposition,
                refusal=refusal, remeasure_route=route,
                destination=p.destination_for(disposition), reasons=(*reasons, *record), confidence=confidence,
                policy=hashes, model_id=self.model, code_sha=code_sha, adjudication=None)

        if veto is not None and veto.refusal is not None:
            first = veto.reasons[0]
            why = f"E veto ({veto.refusal}), so the AI reasoner was not called: {first.text}"
            return decision(None, veto.refusal, [c.Reason(first.rule_id, why)])
        if veto is not None and veto.disposition == "remeasure":
            stands = c.Reason(AI_RULE_ID, "E asks to remeasure, so E's decision stands and the AI reasoner was not "
                                          "called.")
            return decision("remeasure", None, [*veto.reasons, stands], route=veto.remeasure_route)
        if _nothing_measured(request.observation):
            if not request.health.cell_ready:
                why = (f"There are {NO_MEASUREMENT_WHY}, and the cell is not ready, so neither a re-look nor the AI "
                       "reasoner. Refer.")
                return decision(None, "cell_not_ready", [c.Reason(NO_MEASUREMENT_RULE_ID, why)])
            route, more = _remeasure_route(request, policy)
            why = (f"There are {NO_MEASUREMENT_WHY} (height, width, hole state and orientation all unmeasured), so "
                   f"the AI reasoner was not called. {more}")
            return decision("remeasure", None, [c.Reason(NO_MEASUREMENT_RULE_ID, why)], route=route)

        record.append(c.Reason(SPEC_BLOCK_RULE_ID, json.dumps({"version": block.version, "sha256": block.sha256},
                                                              sort_keys=True)))
        try:
            reply = self.provider.complete(system, user)
        except Exception as exc:  # noqa: BLE001 - whatever failed, there is no usable reply
            label = _failure_label(exc)
            LOG.warning("AI reasoner call failed (%s)", label)  # no message, no traceback
            return decision(None, "reasoner_invalid",
                            [c.Reason(AI_RULE_ID, f"The AI reasoner gave no reply ({label}). Refer.")])

        if reply.usage is not None:
            record.append(usage_reason(reply.usage))
        raw = reply.text.encode("utf-8", "replace").decode("utf-8")
        kept = c.Reason(RAW_REPLY_RULE_ID, raw or EMPTY_REPLY)
        try:
            if reply.stop_reason != "end_turn":
                known = reply.stop_reason in ("max_tokens", "refusal", "stop_sequence", "tool_use", "pause_turn")
                raise InvalidReply(f"stop reason {reply.stop_reason if known else 'unexpected'}")
            answer, confidence = check_reply(raw, request)
        except InvalidReply as exc:
            LOG.warning("AI reasoner reply unusable (%s)", exc)
            return decision(None, "reasoner_invalid", [_unusable(exc), kept])

        said = c.Reason(AI_RULE_ID, f"The AI reasoner answered {answer} (confidence {confidence:.2f}).")
        if answer in REFUSAL_ANSWERS:
            return decision(None, answer, [said, kept], confidence)

        gate_notes = []
        if configuration in TWIN_CONFIGURATIONS:
            gate_id, refusal, why = p.check_destination(request, policy, answer)
            if refusal is not None:
                if refusal == "beyond_capability":
                    why += f" The AI's {answer} cannot be carried out. Refer."
                return decision(None, refusal, [c.Reason(gate_id, why), said, kept])
            if why:
                gate_notes.append(c.Reason(gate_id, why))
        route = None
        if answer == "remeasure":
            route, more = _remeasure_route(request, policy)
            said = c.Reason(AI_RULE_ID, f"{said.text} {more}")
        return decision(answer, None, [said, *gate_notes, kept], confidence, route)


def _unusable(exc: InvalidReply) -> c.Reason:
    return c.Reason(AI_RULE_ID, f"The AI reasoner's reply cannot be used ({exc}). Refer.")


def rescore(decision: c.Decision, request: c.Request) -> c.Decision:
    """A stored AI decision under today's reply checks, with no call: the decision decide() now makes from the reply
    the decision kept. Unchanged when no reply was kept (no call, or a failed one) or the reply still passes;
    otherwise reasoner_invalid with the same reasons decide() gives: why, then the kept reply, then the call's record
    (the spec block, when the decision has one, and the usage).
    The store keeps the decision as it was made; a re-score is reported beside it."""
    if decision.request_id != request.request_id:
        raise ReasonerError(f"decision for {decision.request_id} re-scored against request {request.request_id}")
    kept = [r for r in decision.reasons if r.rule_id == RAW_REPLY_RULE_ID]
    if decision.configuration not in AI_CONFIGURATIONS or not kept or decision.refusal == "reasoner_invalid":
        return decision
    try:
        check_reply(kept[0].text, request)
    except InvalidReply as exc:
        record = [r for r in decision.reasons if r.rule_id in (SPEC_BLOCK_RULE_ID, USAGE_RULE_ID)]
        return dataclasses.replace(decision, disposition=None, refusal="reasoner_invalid", remeasure_route=None,
                                   destination=p.destination_for(None), confidence=None,
                                   reasons=(_unusable(exc), kept[0], *record))
    return decision


def _remeasure_route(request: c.Request, policy: p.Policy) -> tuple[str, str]:
    """A remeasure's route as E's: reobserve below the re-observation limit, refer at it; and the words for it."""
    limit, done = policy.rules.max_reobservations, request.reobservation_count
    if done < limit:
        return "reobserve", f"Re-observation {done + 1} of {limit}."
    return "refer", f"Already re-observed {done} times (limit {limit}): refer for human measurement."


def _nothing_measured(observation: c.Observation) -> bool:
    """No height, width, hole state or orientation. The kind alone is not a measurement."""
    return (observation.height_mm is None and observation.width_mm is None
            and observation.hole.state == "unknown" and observation.orientation == "unknown")


def _check_unspent(request: c.Request, configuration: str, spent: set[str], cap: int) -> None:
    case_id = request.case.case_id
    if request.request_id in spent:
        raise AlreadyCalled(f"request {request.request_id} of case {case_id} has had its one AI decision under "
                            f"configuration {configuration}: another look is a new request with "
                            "reobservation_count + 1")
    if len(spent) >= cap:
        raise AlreadyCalled(f"case {case_id} has had its {cap} AI decision{'s' if cap > 1 else ''} under "
                            f"configuration {configuration} (the first look and {cap - 1} re-observations): "
                            "a repeated trial needs a new case_id")


def decide_once(reasoner: AIReasoner, store: DecisionStore, request: c.Request, policy: p.Policy, prompt: Prompt,
                configuration: str, code_sha: str,
                extra_reasons: tuple[c.Reason, ...] = ()) -> tuple[int, c.Decision]:
    """Decide and record: (decision_id, decision). Everything that would stop the record is checked before the call,
    so a call is not spent on a reply that cannot be kept. `extra_reasons` are appended before recording."""
    with reasoner.lock:
        store.check_request(request)
        recorded = store.decided_requests(request.case.case_id, configuration)
        decision = reasoner.decide(request, policy, prompt, configuration, code_sha, recorded)
        if extra_reasons:
            decision = dataclasses.replace(decision, reasons=decision.reasons + tuple(extra_reasons))
        return store.record(request, decision), decision


def enabled() -> bool:
    return os.environ.get(ENABLE_ENV, "0").lower() in ("1", "true", "yes", "on")


def sdk_installed() -> bool:
    """True if the anthropic package can be imported. It is looked for, not imported."""
    try:
        return importlib.util.find_spec("anthropic") is not None
    except (ImportError, ValueError):
        return False


def build_reasoner() -> AIReasoner | None:
    """The reasoner for this process, or None: the default. Off unless switched on, and off without a key or
    without the optional anthropic package."""
    if not enabled():
        return None
    if not os.environ.get(KEY_ENV, ""):
        LOG.warning("%s is on but %s is not set; the AI reasoner stays off", ENABLE_ENV, KEY_ENV)
        return None
    if not sdk_installed():
        LOG.warning("%s is on but %s; the AI reasoner stays off", ENABLE_ENV, SDK_MISSING)
        return None
    return AIReasoner(AnthropicProvider())


def off_reason() -> str:
    """Why build_reasoner() gives None, for the operator."""
    if not enabled():
        return f"The AI reasoner is off. Set {ENABLE_ENV}=1 and {KEY_ENV} before starting the viewer."
    if not os.environ.get(KEY_ENV, ""):
        return f"The AI reasoner is off: {KEY_ENV} is not set."
    if not sdk_installed():
        return f"The AI reasoner is off: {SDK_MISSING}."
    return "The AI reasoner is off."

