# Reasoner prompt (#83, part of #80)

The AI reasoner (configurations C, D and F, `src/reachy_ai/reasoner/ai.py`) sends a system prompt and one user message
per observation. The system prompt is a file, `config/disposition/prompt_v*.md`, followed by the specification's
designs and tolerances, which `ai.system_prompt()` appends as JSON. The user message is `ai.model_input()`: health,
the expected design, the look count, the observation, and in D and F the twin's path feasibility.

| file | SHA-256 | status |
|---|---|---|
| `prompt_v1.md` | `33325763ea98952ee25638566c5a018ac3c609489ef57a00bb08b4c01e0a3a77` | kept unchanged, so that any decision made with it stays traceable; selectable in the viewer |
| `prompt_v2.md` | pinned in `tests/test_reasoner_prompt.py` | the default (`ai.PROMPT_FILE`), from the review below |

A committed prompt never changes. A change is a new version, and the test fails if either file's bytes move.

## How v2 was made

- **Who reviewed it.** Opus reviewed v1, as #83 asks ("Have Opus review the prompt before the first tuned version").
- **What it was read against.** `spec_v2.yaml` (designs, tolerances, authority policy), `rules_v3.yaml`, the
  `disposition_decision.v1` contract (`contract.py`), and what `ai.py` actually sends and accepts.
- **No API call was made.** No case of any split was shown to a model.
- **Nothing in v2 comes from a case.** No development or held-out result, render, scene or look was used. Every
  sentence traces to a field definition in the contract or the spec, or to a general rule in `rules_v3.yaml`.
- **v2 has not been tuned.** It is the reviewed first version. Tuning waits for the frozen split (#80 gate 1).

## What the review found in v1

1. **The expected design could be read as the answer.** v1 described `expected_design_id` as "what the part is meant
   to be", with nothing about how to use it. A model could give the expected design's disposition, or fill in a
   hidden feature from it. In E the expected design is only a consistency check (R8): a contradiction is remeasure
   and an unlisted design is spec_unknown.
2. **No abstention condition was named.** v1 said only "when you are unsure, do not commit". It named none of the
   general conditions under which E abstains:
   - a missing measurement;
   - a flag that hides a deciding feature;
   - an orientation that is not upright;
   - an interval straddling the height-class boundary or a nominal limit;
   - a size wholly outside the nominals;
   - an unknown hole where the family's dispositions differ by the hole.
3. **The measurements were described, but not how to read them.** v1 said a value lies within ± bound, but not that
   the whole interval must clear a limit, nor that a limit itself is inside.
4. **The sufficiency flags had no scope.** Nothing said that `feature_not_visible` hides only the hole while every
   other flag hides every feature (rules_v3 `sufficiency.hides`).
5. **`approved_rework_operation: false` was sent without an explanation.** The spec block carried the flag, and the
   prompt never mentioned it. A model could take it to mean that rework cannot be carried out, and answer
   beyond_capability. The authority policy says otherwise: rework means "rework recommended", the part is set aside
   and the quality authority is notified.
6. **The hole minimum was not mentioned.** The spec block sends `hole_min_diameter_mm`, but v1 never said that a
   narrower or unmeasured opening leaves the hole state unknown.
7. **The orientation values were not defined.** The contract's owner definition (a turn about the vertical is still
   upright; `rotated` is a tilt) was missing, so a yawed part could read as "rotated".
8. **The reply schema was described, not stated.** The API already enforces `ai.REPLY_SCHEMA` through
   `output_config.format`. v1's prose said "one of the seven words" and listed eight, counting the four dispositions
   and four refusals.
9. **Two refusals were loose.** `insufficient_evidence` and `remeasure` overlapped: both meant "missing
   information". `beyond_capability` ("what the part needs cannot be carried out") did not say it is about the
   destination path.

## What v2 does

| v2 | matches | why |
|---|---|---|
| "Decide only from the observation … The expected design is a consistency check and never the answer." | R8, contract `Case.expected_design_id` | finding 1 |
| A feature counts only when measured and not hidden; the hole minimum; flag scopes | spec `hole_min_diameter_mm`, rules_v3 `sufficiency.hides`, contract `Sufficiency` | findings 4, 6 |
| Step 1, cell not ready | R1 | v1 had it; v2 makes it first, whatever the observation |
| Step 2, missing, hidden, not upright, height class straddled | R10, R2, R6, R3 | finding 2 |
| Step 3, nominal sizes: wholly outside is spec_unknown, else a crossing is remeasure; a limit is inside | R7 | findings 2, 3 |
| Step 4, unlisted expected design is spec_unknown; a contradiction by a feature that counts is remeasure; unknown is no contradiction | R8 | finding 1 |
| Step 5, hole unknown where it decides | R11 | finding 2 |
| Step 6, the family's single disposition, else spec_unknown | R4, R5 | v1 had it implicitly |
| Step 7, the path: infeasible is beyond_capability, no entry is insufficient_evidence | the R9 gate | finding 9 |
| "Answer `remeasure` whatever `reobservation_count` is" | `max_reobservations`; `ai.py` sets the route | the system, not the model, chooses reobserve or refer |
| Rework with no approved operation is still `rework` | authority `approved_rework_operation`, `dispositions.rework` | finding 5 |
| Orientation values defined | contract `Observation` docstring (owner, 2026-11-28) | finding 7 |
| The JSON Schema, verbatim | `ai.REPLY_SCHEMA` (the test compares them) | finding 8 |

The steps keep E's order, so where E and the prompt both apply, the first condition that fires is the same one. A
general rule written once in `rules_v3.yaml` is restated in general terms. Rule ids, configuration letters and file
versions are not named, because the model needs the condition, not the bookkeeping.

### Deliberately left out

- **Scoring costs.** They are a measurement of the system, and showing them would invite gaming the metric.
  The sentence "a wrong disposition costs more than declining to decide" is kept from v1.
- **Thresholds as numbers.** The prompt names the tolerance fields and the model reads the values from the appended
  specification. When the spec changes, the prompt does not.
- **Colour.** No spec version declares a colour requirement, and `model_input` does not send colour.
- **Authority roles and names, the split, case or instance names, rule ids.** None of them is needed to decide, and
  some (an instance name) would state the answer.
- **Anything specific to a held-out combination** (`split_v0.yaml` `held_out`: holed blocks lying, tall cylinders
  partly occluded, a part inconsistent with the twin, a defocused short part, the two injected cell faults).
  - The general conditions that also cover them stay. They come from the contract and the rules, not from those
    cases: orientation, the sufficiency flags, the expected-design check, the twin gate, `cell_ready`.
  - Nothing is worded for them, and no held-out case was looked at.

## What the tests hold (`tests/test_reasoner_prompt.py`)

- **Hashes.** Both files are pinned by SHA-256, the default is v2, and there is no other `prompt_v*.md`.
- **Names.** Every backticked name in v2's prose is a field or an enum value of the contract, a key or value of the
  appended spec block, or a reply field. A misspelt or invented field fails.
- **Coverage.** Every field the model is shown, under C, D and F, for every committed fixture request, is named, and
  so is every tolerance.
- **The reply schema.** The fenced schema equals `ai.REPLY_SCHEMA`, and `reasoner_invalid` (the module's own
  refusal) does not appear.
- **Nothing case-specific.**
  - No design id, split entry id, split or held-out wording, instance, lot, scene, pool, configuration or file
    version appears.
  - No rule id or person's name appears.
  - There is no number of the prompt's own beyond the step numbers and the 0–1 range.

## Open points for the owner

- **C is now "the AI given the general rules in prose", not "the AI given only the spec".** That is what "name the
  abstention conditions in general terms" asks. It changes what C against E measures: whether a model applies stated
  rules to the evidence the way the deterministic rules do, rather than whether it finds them unaided. v1 stays
  selectable if the study wants the unaided version as well.
- **Lying short cylinders.** By step 2 (not upright), v2 asks for remeasure. That matches E, not the owner's
  `reject`, which is recorded as an open question for the authors in `docs/DEV_RESULTS_SIM.md`. The prompt follows
  the general rule until the policy says otherwise.
- **Cost.** v2 is longer than v1: 7,400 bytes against 2,807, about 2.6 times as many. It is the same for every
  request, so it can be cached. `ai.py` does not ask for caching yet.

## prompt_c0: configuration C0, the AI alone (owner, 2026-11-30)

`config/disposition/prompt_c0.md` (sha256 `d74a478a…`, pinned in `tests/test_reasoner_prompt.py`) is C0's prompt,
and only C0's (`ai.prompt_for`, `ai.check_prompt`).
- **What it gives:** the task, the observation fields, the answer words (`remeasure` and every refusal included)
  and the reply schema, verbatim.
- **What it leaves out:** abstention rules, measurement rules and anything of E's logic. A test keeps conditional
  wording, rule words and thresholds out of it.
- **What follows it:** the specification block, the same one as for every prompt. C0 and C therefore differ only in
  the prompt file.
- **Unchanged:** `prompt_v1` and `prompt_v2`.

One effect, seen in the 100-case C0 sample (`docs/DEV_RESULTS_SIM.md`):
- **The gap:** the spec block carries `approved_rework_operation: false`, but not the spec's definition of rework
  (`authority.dispositions.rework`: "rework recommended", the part goes to a rework bin).
- **What C0 did:** read the flag alone as "the rework cannot be carried out" and answered `beyond_capability` for
  PART220.
- **Why C does not:** `prompt_v2` states that meaning in prose.
