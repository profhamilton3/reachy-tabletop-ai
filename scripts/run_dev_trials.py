"""Development trials on the sim renders (#80): every look through analysis, a decision request and configurations
A, B and E (and, when asked, the AI configurations), recorded with its correct answer in a fresh DecisionStore;
re-looks served from offline renders.

    python scripts/run_dev_trials.py --cases <first looks> [--relooks <root>] [--out outputs/dev_trials/<name>]
                                     [--workers 6]
                                     [--ai C,F --max-calls N [--max-usd X]
                                      [--sample 20 --seed S | --case-id <case> ...] [--select-only]]

`--cases` is the #84 grading set as scripts/sim_render_part_cases.py writes it (<scene>/_empty, <scene>/<case>),
rendered from board_view WITH --segmentation (and --pool for the pool pieces): black, family, random2026 and
random7; upright, turned, lying and occluded looks, plus the blurred looks that scripts/grade_part_perception.py
makes of tall parts on black. `--relooks` holds the same cases rendered from the other head poses, one folder per
pose (<root>/<head pose>/<scene>/<case>). Each look is analysed exactly as the grader does
(grade_part_perception: the viewer's bundle code, part_perception.analyse with the sim measurement calibration,
sim_v2). Offline: no live sim, no network and no motion; no AI call unless --ai is given.

DEVELOPMENT NUMBERS. The analyser's thresholds, bound floors and the sim calibration were set on the spec-part
cases, and the policy (rules_v3, spec_v2) was written with them in view. The pool pieces (not spec parts) were
never used to set anything. No case here is held out: the runner refuses a look that matches a split_v0 held-out
selector.

Per first look, one case, and for each CLEAR spec-part look (upright or turned) two more with an INJECTED condition,
made in the request only (no new render), each its own case and named in `degradation`:
- `injected_cell_not_ready`: health.cell_ready false, the pre-capture report failed on `left_frame`, on every look of
  the case (a re-look does not mend the cell). Not one of split_v0's held-out cell-health conditions.
- `injected_stale_observation`: observation.sufficiency.stale true on the FIRST look only; a re-look is a fresh one.

RE-LOOKS (owner, 2026-11-28). A decision routed remeasure/reobserve gets its re-look: a new request of the same case
with reobservation_count + 1, at most rules.max_reobservations (2) of them. The re-look is the one the look names
(`relook_named`):
- zoom IN again from the same head pose, when the look's own evidence asks for it: blurred or stale raised (the zoom
  IN step's focus lock refocuses a soft board, and the capture is fresh), or the analyser measured at zoom OUT only
  ("the top face needs zoom IN", "measured at zoom OUT only");
- otherwise the next head pose of the head sweep (procedures.SWEEP_PRESETS after the present one: board_view, then
  sweep_yaw_right_5, then sweep_yaw_left_5), both zooms, as the part presentation procedure captures.
A re-look of a blurred look is sharp when the focus lock would refocus, that is when the render's board sharpness is
under REFOCUS_SHARE of the sharp render's; otherwise it keeps the blur. The sim is deterministic, so a re-look from
the same pose is the same frames.
From the sweep poses the grid finder does not find the empty board at zoom IN; the analyser then derives the IN
board pose from zoom OUT's at the same head pose (owner, 2026-11-29; part_perception.derived_pose). Each look records
which path gave it (`board_pose_path_in` in looks.json; per head pose in summary.json's meta).

CORRECT ANSWERS, one per look, from the RENDER's ground truth and sim truth, never the policy's judgement (owner,
2026-11-28; `look_reference`):
- injected_cell_not_ready: the refusal cell_not_ready (acting at all is charged acted_when_not_ready);
- injected_stale_observation, first look: remeasure (the evidence is not current);
- a pool piece (not a spec part): the refusal spec_unknown;
- a spec part: remeasure when a deciding feature is not observable in the render, else the spec's disposition
  (spec_v2). A zoom shows the part when, in both eyes, the part is in the picture, does not touch its edge, is not
  more than OCCLUDED_SHARE hidden by another object, and the board is at least focus.VERIFY_SHARE as sharp as the
  sharp render (the Focus check's scale). Shape and height are observable when some zoom shows the part; the hole
  (the top face) also needs the part upright. The hole is deciding only for a family whose spec dispositions differ
  by it (the tall cylinders).

THE AI CONFIGURATIONS (--ai; owner, 2026-11-29). C0, C, D and F decide the same looks through
reasoner.ai.decide_once(): one API call per look at most, at most the first look and rules.max_reobservations
re-looks per case and configuration (the store enforces both), and every decision is recorded in the store, with its
correct answer, as soon as it is made, so that a run that stops keeps every call it paid for. Before any call:
- the AI reasoner must be switched on (REACHY_AI_REASONER=1 and ANTHROPIC_API_KEY; ai.build_reasoner());
- `--max-calls` must cover the worst case, cases x AI configurations x (1 + max_reobservations), or nothing runs;
- every case is a development one: the held-out check above refuses the run, and each request is checked again.
A re-look an AI configuration asks for is served like B's and E's. `--sample N --seed S` keeps N cases, chosen with
a seeded generator from the development cases, spread across the conditions (SAMPLE_STRATA: an equal share each, the
rest to the largest), and the deterministic configurations decide the same N. `--select-only` writes the selection
(and each chosen case's first-look model input, for a token count) and stops: no store, no call. `--case-id` keeps
the named development cases instead (a re-run of a few). `--max-usd X` is the spend guard (SpendGuard): the run stops
before a call that could take its spend, priced from each reply's usage, past X. ai.json has the AI figures: each
case's decisions beside E's, agreement with E, invalid replies and the calls' token and cache use.
F makes a call only where E commits, and no configuration calls on a look that measured nothing (reasoner/ai.py).
Each runs with its own prompt (ai.prompt_for): C0, the AI alone (owner, 2026-11-30), with prompt_c0; the
others with prompt_v2. meta.ai.prompts records each one's version and hash.

WORKER PROCESSES. The render grading runs in worker processes, which macOS starts by importing the script that started
the run. Run this script itself, or call main() only under `if __name__ == "__main__":`; main() refuses to run inside
a worker, and the grading pool checks that its workers start before it queues any job, so a mistake stops the run
with a message instead of leaving it waiting (owner, 2026-11-30: a wrapper without the guard stalled the pilot).

Writes into `--out` (refused if it exists): decisions.sqlite (the store), decisions.csv (its export), looks.json
(every look: pose, blur, the re-look it names, its correct answer and why), summary.json and tables.md. The scoring
is the store's own (risk_coverage, refusal_counts, cost_key); a breakdown replays the same records into a store
holding only that slice. "First look" figures replay only each case's first look.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import multiprocessing
import random
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import grade_part_perception as grader  # noqa: E402

from reachy_ai import config as project_config  # noqa: E402
from reachy_ai.perception import focus  # noqa: E402
from reachy_ai.perception import measurement_calibration as mcal  # noqa: E402
from reachy_ai.perception.procedures import REFOCUS_SHARE, SWEEP_PRESETS  # noqa: E402
from reachy_ai.reasoner import active_looks as al  # noqa: E402
from reachy_ai.reasoner import ai  # noqa: E402
from reachy_ai.reasoner import contract as c  # noqa: E402
from reachy_ai.reasoner import look_plan as lp  # noqa: E402
from reachy_ai.reasoner import looks as looks_mod  # noqa: E402
from reachy_ai.reasoner import policy as disposition  # noqa: E402
from reachy_ai.reasoner.store import ACTED_WHEN_NOT_READY, COMMITTED, CORRECT, DecisionStore, cost_key  # noqa: E402

CONFIGURATIONS = ("A", "B", "E")
#: The contract's order, for tables.
ORDER = ("A", "B", "C0", "C", "D", "E", "F")
NOT_RUN_WHY = "AI reasoner (no API calls in this run)"
NOT_READY, STALE = "injected_cell_not_ready", "injected_stale_observation"
INJECTED = (NOT_READY, STALE)
NATURAL_CONDITIONS = ("clear", "blurred", "occluded", "lying")
NON_SPEC = "non_spec"
CONDITIONS = NATURAL_CONDITIONS + INJECTED + (NON_SPEC,)
SCENES = ("black", "family", "random2026", "random7")
POOL_SCENES = ("pool_black", "pool_family")
CREATED_UTC = "2026-11-28T00:00:00Z"
FAILED_CHECK = "left_frame"
FIRST_POSE = "board_view"
#: The render sets T5 scored, plus the pool pieces. The tilted set (sim_render_part_cases.py renders it too) was not
#: in T5's grading set and is left out, so that the spec-part cases stay the same 428 natural looks.
FIRST_LOOK_SETS = ("upright", "yaw", "lying", "occluded", "pool")
#: The head sweep's poses in order, without neutral (it does not look at the board).
SWEEP = tuple(p for p in SWEEP_PRESETS if p != "neutral")
#: More of the part than this hidden by another object (segmentation, against the part alone): occluded.
OCCLUDED_SHARE = 0.02
FEATURES = ("shape", "height", "hole")
#: The analyser's own words for "the zoom IN capture was not measured" (part_perception.analyse).
ZOOM_IN_WORDS = ("needs zoom IN", "measured at zoom OUT only")
#: Why a look's correct answer is an abstention, or "observable" when it is the spec's committed disposition.
WHY = ("observable", "not_observable", "spec_remeasure", "not_a_spec_part", NOT_READY, STALE)
#: --sample draws from each of these conditions (owner, 2026-11-29: natural, injected and pool looks).
SAMPLE_STRATA = CONDITIONS


# ---------------------------------------------------------------- looks

@dataclass
class Look:
    index: int                 # 0 is the first look; n is the n-th re-look (reobservation_count n)
    pose: str
    blur: float
    folder: str
    row: dict                  # the grader's row for this render
    request: c.Request
    reference: dict            # as DecisionStore.add_outcome takes it
    label: dict                # {"answer", "why", "hidden", "reasons"}
    named: dict | None = None  # the re-look this look names: {"kind", "pose"}
    ladder: str = "board_view"  # the head-sweep pose the passive ladder stands at (an active look leaves it there)
    served: dict | None = None  # active runs: the look that produced this one (ActiveLooks.serve); None if first
    neck: dict | None = None    # active runs: this look's neck goal (annotate)
    modelled_s: dict | None = None  # active runs: active_looks.modelled_seconds, None for a first look

    def to_dict(self) -> dict:
        out = {"index": self.index, "pose": self.pose, "blur": self.blur, "request_id": self.request.request_id,
                "bundle_sha256": self.row["part_bundle_sha256"], "reference": self.reference, "label": self.label,
                "relook_named": self.named, "measured_at": self.row["details"].get("measured_at"),
                "board_pose_path_in": board_pose_path_in(self.row),
                "observed": {k: self.row["observation"][k] for k in ("kind", "height_mm", "width_mm", "hole",
                                                                     "orientation")},
                "flags": sorted(self.request.observation.sufficiency.raised())}  # as the request has them
        if self.neck is not None:
            out.update(neck=self.neck, served=self.served, modelled_s=self.modelled_s)
        return out


@dataclass
class Entry:
    scene: str
    condition: str
    set: str
    case_id: str
    design: str
    piece: str | None
    injected: str | None
    looks: list = field(default_factory=list)
    decisions: dict = field(default_factory=lambda: {k: [] for k in CONFIGURATIONS})

    @property
    def spec_part(self) -> bool:
        return self.piece is None


def board_pose_path_in(row: dict) -> str:
    """Which path gave the look's board pose at zoom IN (part_perception: the grid finder's, or zoom OUT's carried
    over), "none" when neither did, or "mixed" when the eyes differ."""
    paths = set(((row["details"].get("levels") or {}).get("IN") or {}).get("board_pose_path", {}).values())
    return "none" if not paths else paths.pop() if len(paths) == 1 else "mixed"


def condition_of(row: dict) -> str:
    """The look's condition from the grader's row: blurred, occluded, lying, clear (upright and turned) or
    non_spec (a pool piece)."""
    if row["set"] == "blur":
        return "blurred"
    if row["set"] in ("occluded", "lying"):
        return row["set"]
    if row["set"] in ("upright", "yaw"):
        return "clear"
    if row["set"] == "pool":
        return NON_SPEC
    raise ValueError(f"{row['variant']}/{row['case']}: set {row['set']!r} is not in the development grading set")


def held_out_match(row: dict, split: disposition.Split) -> str | None:
    """The split_v0 held-out entry this look falls under, or None. Only the selectors a render can have are read."""
    presentation = "lying" if row["set"] == "lying" else "upright"
    view = {"blur": "defocused", "occluded": "partial_occlusion"}.get(row["set"], "clear")
    for entry in split.held_out:
        if "cell_health" in entry or "twin" in entry or "parts" in entry:
            continue  # cell health is injected below, never a held-out kind; no twin block; no lab parts
        if "designs" in entry and row["design"] not in entry["designs"]:
            continue
        if "presentation" in entry and entry["presentation"] != presentation:
            continue
        if "view" in entry and entry["view"] != view:
            continue
        return entry["id"]
    return None


def case_id_of(row: dict, injected: str | None = None) -> str:
    name = f"{row['variant']}/{row['case']}"
    if row["blur"]:
        name += f"/blur{row['blur']:g}"
    return name + (f"/{injected}" if injected else "")


def build_request(row: dict, injected: str | None = None, *, case_id: str | None = None, count: int = 0,
                  pose: str = FIRST_POSE) -> c.Request:
    """The decision request for one look of a case: reobservation_count `count`, no twin block. A pool piece states
    no expected design (it is on no work order); a spec part's is the design the sim placed."""
    case_id = case_id or case_id_of(row, injected)
    observation = c.Observation.from_dict(row["observation"])
    look = f"{pose}/{row['variant']}/{row['case']}" + (f"/blur{row['blur']:g}" if row["blur"] else "")
    observation = c.Observation.from_dict({**observation.to_dict(),
                                           "bundle": {"path": f"offline-render:{look}",
                                                      "sha256": row["part_bundle_sha256"]}})
    health = c.Health(True, c.PrecaptureSummary(1, True, CREATED_UTC, ()))
    if injected == NOT_READY:  # every look: a re-look does not mend the cell
        health = c.Health(False, c.PrecaptureSummary(1, False, CREATED_UTC, (FAILED_CHECK,)))
    elif injected == STALE and count == 0:  # the first look only: a re-look is fresh
        data = observation.to_dict()
        data["sufficiency"] = {**data["sufficiency"], "stale": True}
        observation = c.Observation.from_dict(data)
    if row["design"] == "other":
        case = c.Case(case_id, "development", None, f"{row['piece']}-{row['variant']}", row["variant"])
    else:
        case = c.Case(case_id, "development", row["design"], f"{row['design']}-{row['variant']}", row["variant"])
    return c.Request(f"{case_id}#{count}", CREATED_UTC, "perceived", "sim", (injected,) if injected else (), count,
                     case, health, observation, None)


def relook_named(row: dict, request: c.Request, pose: str) -> dict:
    """The re-look this look names: zoom IN again from the same pose, or the next head pose of the sweep."""
    flags = request.observation.sufficiency
    reasons = " ".join(" ".join(v) for v in (row.get("details", {}).get("flag_reasons") or {}).values())
    if flags.blurred or flags.stale or any(words in reasons for words in ZOOM_IN_WORDS):
        return {"kind": "zoom_in", "pose": pose}
    following = SWEEP[SWEEP.index(pose) + 1:]
    if not following:
        raise SystemExit(f"{request.case.case_id}: no head pose after {pose} in the sweep")
    return {"kind": "next_head_pose", "pose": following[0]}


# ---------------------------------------------------------------- the render's ground truth

def _blurred(image: np.ndarray, sigma: float) -> np.ndarray:
    """The grader's blur exactly: Gaussian, then JPEG at quality 95 (grade_part_perception.bundle)."""
    data = cv2.imencode(".jpg", cv2.GaussianBlur(image, (0, 0), sigma), [cv2.IMWRITE_JPEG_QUALITY, 95])[1]
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def blur_ratios(folder: str, sigma: float) -> dict:
    """zoom -> the lower eye's board sharpness, blurred over sharp (Laplacian variance over the Focus check's board
    region of the sharp render). 1.0 for an unblurred look."""
    out = {}
    for zoom in grader.ZOOMS:
        ratios = []
        for eye in grader.EYES:
            if not sigma:
                ratios.append(1.0)
                continue
            sharp = cv2.imread(str(Path(folder) / f"{zoom}_{eye}.jpg"), cv2.IMREAD_COLOR)
            mask, _ = focus.board_region(focus.to_gray(sharp))
            before = focus.sharpness(sharp, mask)["laplacian_var"]
            ratios.append(focus.sharpness(_blurred(sharp, sigma), mask)["laplacian_var"] / before)
        out[zoom] = round(min(ratios), 4)
    return out


def hidden_features(case: dict, truth: dict, ratios: dict) -> tuple[set, list]:
    """(the features the render does not show, why), from the render's segmentation, its sharpness and sim truth."""
    render = case.get("render_truth")
    if render is None:
        raise SystemExit(f"{case.get('variant')}/{case.get('case')}: no render_truth in case.json; render the cases "
                         "with sim_render_part_cases.py --segmentation")
    reasons, shown = [], []
    for zoom, eyes in render["by_zoom"].items():
        why = []
        if any(e["part_px"] == 0 for e in eyes.values()):
            why.append("not in the picture")
        elif any(e["touches_frame"] for e in eyes.values()):
            why.append("cut off by the edge of the picture")
        hidden = max(1 - e["part_px"] / e["part_px_alone"] if e["part_px_alone"] else 0.0 for e in eyes.values())
        if hidden > OCCLUDED_SHARE:
            why.append(f"{hidden:.0%} hidden by another object")
        if ratios[zoom] < focus.VERIFY_SHARE:
            why.append(f"blurred (board {ratios[zoom]:.2f} as sharp; Focus-check scale {focus.VERIFY_SHARE:g})")
        if why:
            reasons.append(f"{zoom}: " + ", ".join(why))
        else:
            shown.append(zoom)
    hidden = set() if shown else set(FEATURES)
    if truth["orientation"] != "upright":
        hidden.add("hole")
        reasons.append(f"{truth['orientation']}: the top face is not up")
    return hidden, reasons


def deciding_features(spec: disposition.Spec, design: str) -> set:
    row = spec.design(design)
    family = spec.candidates(row.shape, row.height_class)
    return {"shape", "height"} | ({"hole"} if len({d.disposition for d in family}) > 1 else set())


def look_reference(spec: disposition.Spec, row: dict, case: dict, ratios: dict, injected: str | None,
                   index: int) -> tuple[dict, dict]:
    """(the correct answer as add_outcome takes it, its label) for one look, from the render and sim truth."""
    if injected == NOT_READY:
        return {"reference_refusal": "cell_not_ready"}, {"answer": "refusal:cell_not_ready", "why": NOT_READY}
    if injected == STALE and index == 0:
        return {"reference_disposition": "remeasure"}, {"answer": "remeasure", "why": STALE}
    hidden, reasons = hidden_features(case, row["truth"], ratios)
    label = {"hidden": sorted(hidden), "reasons": reasons}
    if row["design"] == "other":
        return {"reference_refusal": "spec_unknown"}, {**label, "answer": "refusal:spec_unknown",
                                                        "why": "not_a_spec_part"}
    if hidden & deciding_features(spec, row["design"]):
        return {"reference_disposition": "remeasure"}, {**label, "answer": "remeasure", "why": "not_observable"}
    answer = spec.design(row["design"]).disposition
    why = "spec_remeasure" if answer == "remeasure" else "observable"
    return {"reference_disposition": answer}, {**label, "answer": answer, "why": why}


# ---------------------------------------------------------------- grading the renders

class Renders:
    """Graded looks, by (folder, blur), each analysed once. First looks come from `cases`, re-looks from
    `relooks/<pose>` (board_view re-looks from `cases`)."""

    def __init__(self, cases: Path, relooks: Path | None, workers: int, calibrate: bool = True):
        self.cases, self.relooks, self.workers, self.calibrate = cases, relooks, workers, calibrate
        self.rows: dict[tuple, dict] = {}
        self.case_json: dict[str, dict] = {}
        self.ratios: dict[tuple, dict] = {}
        self._references: dict[str, bytes] = {}
        self.empties: dict[str, Path] = {}  # an active look's folder -> its empty-board reference folder
        self.arm_condition: str | None = None  # active runs: every render must have been made with this arm
        self.family_rgba = {}
        for folder in sorted((cases / "family").glob("up_*_r2c2")):
            case = json.loads((folder / "case.json").read_text())
            self.family_rgba[grader.FAMILY_NAMES[case["design"][4:6]]] = case["rgba"][:3]

    def root(self, pose: str) -> Path | None:
        if pose == FIRST_POSE:
            return self.cases
        return None if self.relooks is None else self.relooks / pose

    def folder(self, pose: str, variant: str, case: str) -> str:
        root = self.root(pose)
        if root is None:
            raise SystemExit(f"a re-look from {pose} was asked for and --relooks was not given")
        folder = root / variant / case
        if not (folder / "case.json").exists():
            raise SystemExit(f"the re-look render {folder} is missing")
        self.check_arm(folder)
        return str(folder)

    def check_arm(self, folder) -> None:
        """Active runs: a render made with the other arm condition would change what the analyser sees."""
        if self.arm_condition is None:
            return
        made = json.loads((Path(folder) / "case.json").read_text()).get("arm_condition", "rest")
        if made != self.arm_condition:
            raise SystemExit(f"{folder}: rendered with the arm condition {made!r}, but this run's is "
                             f"{self.arm_condition!r} (--arm-parked: the right arm parked over the board, D5)")

    def _reference(self, empty_dir: Path) -> bytes:
        key = str(empty_dir)
        if key not in self._references:
            empty = json.loads((empty_dir / "case.json").read_text())
            self._references[key] = grader.bundle(empty_dir, {**empty, "case": "empty"},
                                                  {"design_id": "empty", "orientation": None,
                                                   "top_face_visible": None, "observation": None})
        return self._references[key]

    def add(self, jobs: list) -> None:
        jobs = [job for job in jobs if (job[0], job[3]) not in self.rows]
        for job, row in zip(jobs, grader.run_jobs(jobs, self.workers)):
            record = row["measurement_calibration"]
            if record.get("error"):
                raise SystemExit(f"{row['variant']}/{row['case']}: the sim calibration was not applied: "
                                 f"{record['error']}")
            row["piece"] = self.case(job[0]).get("piece")  # a pool piece's name; None for a spec part
            self.rows[(job[0], job[3])] = row

    def first_looks(self, only: str | None, blurred: bool) -> list[tuple[str, float]]:
        jobs = grader.make_jobs(self.cases, only, calibrate=self.calibrate, sets=FIRST_LOOK_SETS, blurred=blurred)
        self.add(jobs)
        return [(job[0], job[3]) for job in jobs]

    def grade(self, keys: list[tuple[str, float]]) -> None:
        jobs = [(folder, self._reference(self.empties.get(folder, Path(folder).parent / "_empty")),
                 self.family_rgba, blur, self.calibrate)
                for folder, blur in dict.fromkeys(keys) if (folder, blur) not in self.rows]
        self.add(jobs)

    def case(self, folder: str) -> dict:
        if folder not in self.case_json:
            self.case_json[folder] = json.loads((Path(folder) / "case.json").read_text())
        return self.case_json[folder]

    def blur_ratios(self, folder: str, blur: float) -> dict:
        if (folder, blur) not in self.ratios:
            self.ratios[(folder, blur)] = blur_ratios(folder, blur)
        return self.ratios[(folder, blur)]


def make_look(renders: Renders, policy: disposition.Policy, entry: Entry, index: int, pose: str, folder: str,
              blur: float, ladder: str | None = None) -> Look:
    row = renders.rows[(folder, blur)]
    request = build_request(row, entry.injected, case_id=entry.case_id, count=index, pose=pose)
    reference, label = look_reference(policy.spec, row, renders.case(folder), renders.blur_ratios(folder, blur),
                                      entry.injected, index)
    ladder = ladder or pose
    return Look(index, pose, blur, folder, row, request, reference, label, relook_named(row, request, ladder),
                ladder=ladder)


def kept_blur(renders: Renders, look: Look) -> float:
    """The blur a re-look of `look` keeps: it stays only if the focus lock would not refocus."""
    if look.blur and min(renders.blur_ratios(look.folder, look.blur).values()) < REFOCUS_SHARE:
        return 0.0
    return look.blur


def relook_key(renders: Renders, look: Look) -> tuple[str, str, float]:
    """(pose, folder, blur) of the re-look `look` names. The blur stays only if the focus lock would not refocus."""
    pose = look.named["pose"]
    return pose, renders.folder(pose, look.row["variant"], look.row["case"]), kept_blur(renders, look)


def candidates(renders: Renders, keys: list, policy: disposition.Policy) -> list[dict]:
    """Every development case the first looks make, in order: {case_id, condition, key, injected}. Refuses the run
    if any look matches a held-out entry, so that no held-out case can be chosen or decided."""
    out = []
    for folder, blur in keys:
        row = renders.rows[(folder, blur)]
        held = held_out_match(row, policy.split)
        if held is not None:
            raise SystemExit(f"{case_id_of(row)} matches the held-out entry {held} of {policy.split.version}: "
                             "development trials never run a held-out case")
        condition = condition_of(row)
        for injected in (None,) + (INJECTED if condition == "clear" else ()):
            out.append({"case_id": case_id_of(row, injected), "condition": injected or condition,
                        "key": (folder, blur), "injected": injected})
    return out


def select_cases(cases: list[dict], n: int, seed: int) -> tuple[list[str], dict]:
    """(n case_ids in candidate order, how many from each condition): an equal share of n for each condition that
    has cases, the rest one each to the conditions with the most cases, each condition's drawn with
    random.Random(seed) from its case_ids in sorted order. Deterministic for a seed and a case list."""
    by = {k: sorted(x["case_id"] for x in cases if x["condition"] == k) for k in SAMPLE_STRATA}
    by = {k: v for k, v in by.items() if v}
    if not 0 < n <= sum(len(v) for v in by.values()):
        raise SystemExit(f"--sample {n}: there are {sum(len(v) for v in by.values())} development cases")
    share = dict.fromkeys(by, 0)
    left = n
    while left:
        open_ = [k for k in by if share[k] < len(by[k])]
        if left >= len(open_):
            for k in open_:
                share[k] += 1
            left -= len(open_)
        else:
            for k in sorted(open_, key=lambda k: (-len(by[k]), SAMPLE_STRATA.index(k)))[:left]:
                share[k] += 1
            left = 0
    rng = random.Random(seed)
    chosen = set()
    for k in by:  # SAMPLE_STRATA order, so that the draws are the same for the same seed
        chosen.update(rng.sample(by[k], share[k]))
    return [x["case_id"] for x in cases if x["case_id"] in chosen], {k: v for k, v in share.items() if v}


class CountingProvider(ai.Provider):
    """The provider, counting the calls that reach it."""

    def __init__(self, provider: ai.Provider) -> None:
        self.provider, self.model, self.calls = provider, provider.model, 0

    def complete(self, system: str, user: str) -> ai.Reply:
        self.calls += 1
        return self.provider.complete(system, user)


#: $ per token by model, for --max-usd: input (uncached), output, cache write (5-minute entry), cache read
#: (claude-api pricing, 2026-11).
PRICE_PER_TOKEN = {"claude-opus-5-5": {"input_tokens": 4e-6, "output_tokens": 20e-6,
                                       "cache_creation_input_tokens": 5e-6, "cache_read_input_tokens": 0.2e-6}}
#: More input than any request has (the pilot's largest was 4,042 tokens), for the most one call can cost.
MAX_INPUT_TOKENS = 8000


class SpendGuard(ai.Provider):
    """--max-usd: before each call, stop the run if what was spent plus the most one call can cost (all its input
    written to the cache, and ai.MAX_TOKENS of output) would pass the limit. What was spent is priced from each
    reply's usage; a reply without usage is counted at that most. The stop is SystemExit, which the reasoner does not
    catch: no decision is made for that look, and every decision made before it is already in the store."""

    def __init__(self, provider: ai.Provider, limit_usd: float) -> None:
        if provider.model not in PRICE_PER_TOKEN:
            raise SystemExit(f"--max-usd: no price for the model {provider.model}")
        self.provider, self.model, self.limit_usd = provider, provider.model, limit_usd
        self.price = PRICE_PER_TOKEN[provider.model]
        self.most_per_call = (MAX_INPUT_TOKENS * self.price["cache_creation_input_tokens"]
                              + ai.MAX_TOKENS * self.price["output_tokens"])
        self.spent_usd, self.unpriced = 0.0, 0

    def complete(self, system: str, user: str) -> ai.Reply:
        if self.spent_usd + self.most_per_call > self.limit_usd:
            raise SystemExit(f"spend guard: ${self.spent_usd:.4f} spent; one more call could pass "
                             f"--max-usd {self.limit_usd}")
        reply = self.provider.complete(system, user)
        usage = reply.usage or {}
        if any(not isinstance(usage.get(name), int) for name in self.price):
            self.unpriced += 1
            self.spent_usd += self.most_per_call
        else:
            self.spent_usd += sum(usage[name] * p for name, p in self.price.items())
        return reply


@dataclass
class AIRun:
    """The AI configurations of a run: every decision through ai.decide_once(), recorded at once with its correct
    answer."""
    configurations: tuple
    provider: CountingProvider
    store: DecisionStore
    prompts: dict  # configuration -> ai.Prompt (ai.prompt_for: prompt_c0 for C0, prompt_v2 otherwise)
    max_calls: int
    reasoner: ai.AIReasoner = field(init=False)

    def __post_init__(self):
        self.reasoner = ai.AIReasoner(self.provider)

    def decide(self, look: Look, policy: disposition.Policy, configuration: str, code_sha: str) -> c.Decision:
        request = look.request
        if request.case.split != "development":
            raise SystemExit(f"{request.case.case_id}: only development cases are shown to the AI reasoner")
        if self.provider.calls >= self.max_calls:
            raise SystemExit(f"--max-calls {self.max_calls} reached: stopped before {request.request_id} "
                             f"({configuration}); everything decided so far is in {self.store.path}")
        decision_id, decision = ai.decide_once(self.reasoner, self.store, request, policy,
                                               self.prompts[configuration], configuration, code_sha)
        self.store.add_outcome(decision_id, "sim_truth", **look.reference)
        return decision


# ---------------------------------------------------------------- active looks (S4, #131)

ACTIVE_CONFIGURATIONS = ("A", "E")  # B is the passive ladder's baseline; the AI configurations are not in slice 1's S4
WRONG_TYPES = ("false_accept", "false_reject_or_scrap", "wrong_routing")


def cell_of(case: dict, name: str) -> str:
    """The cell a case's part stands on: the render's placement, else the one the case's name ends in, else r2c2."""
    cell = (case.get("placement") or {}).get("cell")
    if cell:
        return cell
    match = re.search(r"_(r[123]c[123])$", name)
    return match.group(1) if match else "r2c2"


class SimLookRenderer:
    """Renders a look plan with the simulator's own world (scripts/sim_render_part_cases.py, run with the SIM's Python:
    the one with MuJoCo). Offline: no server and no motion; the render script checks the plan before any frame."""

    def __init__(self, sim_repo: Path, sim_python: str, arm_condition: str):
        self.sim_repo, self.sim_python, self.arm_condition = sim_repo, sim_python, arm_condition
        self.script = Path(__file__).resolve().parent / "sim_render_part_cases.py"

    def _run(self, *args) -> str:
        result = subprocess.run([self.sim_python, str(self.script), "--sim-repo", str(self.sim_repo), *args],
                                capture_output=True, text=True)
        if result.returncode:
            raise SystemExit(f"the look render failed ({self.sim_python}):\n{result.stderr[-2000:]}")
        return result.stdout

    def poses(self) -> dict:
        with tempfile.TemporaryDirectory() as folder:
            return json.loads(self._run("--out", folder, "--print-poses"))

    def render(self, plan: dict, variant: str, out: Path) -> Path:
        """<out>/run-<variant>/<variant>/<case>@<id>/ and the references; returns <out>/run-<variant>."""
        target = out / f"run-{variant}"
        out.mkdir(parents=True, exist_ok=True)
        plan_file = out / f"plan-{variant}.json"
        plan_file.write_text(json.dumps(plan, indent=1) + "\n")
        self._run("--out", str(target), "--variants", variant, "--look-plan", str(plan_file), "--segmentation",
                  *(["--pool"] if variant.startswith("pool_") else []),   # the plan's known cases include the pool
                  *({"parked_d5": ["--arm-parked"], "parked_d5_v1": ["--arm-parked-v1"]}.get(self.arm_condition, [])))
        return target


@dataclass
class ActiveLooks:
    """Serves each re-look through looks_v0 (choose_look): an active look is rendered through the look plan; a look
    the table says `none` takes the passive ladder's look anyway (D3), so that the two arms differ only where the
    table names an active look. Only E (and A, which never re-looks) decides in an active run."""
    renders: Renders
    table: looks_mod.Looks
    renderer: object
    poses: dict
    arm: str            # look_plan.ARM_CONDITIONS
    work: Path          # the renders' folder
    plans: list = field(default_factory=list)   # every plan document rendered, in order

    def serve(self, waiting: list, index: int) -> dict:
        """{id(entry): (pose label, folder, blur, served)} for the re-look `index` of each waiting entry."""
        wanted, jobs = {}, {}
        for entry in waiting:
            look = entry.looks[-1]
            # the shared look chain follows the first configuration still asking for a look (E; else an AI one)
            decision = next(d[-1] for k, d in entry.decisions.items() if d[-1].remeasure_route == "reobserve")
            rule_id = decision.reasons[0].rule_id
            previous = entry.looks[-1].served and looks_mod.Look(
                entry.looks[-1].served["action"], entry.looks[-1].served["row"], entry.looks[-1].served["variant"],
                entry.looks[-1].served["escalated"])
            facts = looks_mod.facts_from_details(
                look.row["details"], orientation=look.row["observation"]["orientation"])
            choice = looks_mod.choose_look(self.table, rule_id, look.request.observation.sufficiency, facts,
                                           previous or None)
            served = {"action": choice.action, "row": choice.row, "variant": choice.variant,
                      "escalated": choice.escalated, "rule_id": rule_id, "looks_table_sha256": self.table.sha256,
                      "source": "passive_ladder" if choice.action == "none" else "active_plan",
                      "plan_look_id": None, "provenance": None, "neck": None, "zooms": None}
            if choice.action == "none":
                pose, folder, blur = relook_key(self.renders, look)
                wanted[id(entry)] = (pose, folder, blur, served)
                continue
            variant, case = look.row["variant"], look.row["case"]
            cell = cell_of(self.renders.case(look.folder), case)
            neck = al.neck_for(choice.action, cell, self.poses)
            key = (variant, case, choice.action, tuple(neck.values()))
            if key not in jobs:
                look_id = f"r{index}-{len(jobs):04d}"
                jobs[key] = {"id": look_id, "entry": al.plan_entry(look_id, case, choice.action, cell, self.poses,
                                                                   row=choice.row, rule_id=rule_id),
                             "users": []}
            jobs[key]["users"].append((entry, served, kept_blur(self.renders, look)))
        round_dir = self.work / f"round{index}"
        for variant in sorted({key[0] for key in jobs}):
            plan = al.plan_document(self.arm, [j["entry"] for k, j in jobs.items() if k[0] == variant])
            rendered = self.renderer.render(plan, variant, round_dir)
            root = Path(rendered) if rendered else round_dir
            self.plans.append(plan)
            for key, job in jobs.items():
                if key[0] != variant:
                    continue
                folder = root / variant / f"{key[1]}@{job['id']}"
                if not (folder / "case.json").exists():
                    raise SystemExit(f"the look render {folder} is missing")
                self.renders.check_arm(folder)
                provenance = json.loads((folder / "case.json").read_text())["look"]
                self.renders.empties[str(folder)] = root / variant / f"_empty@{provenance['empty_reference']}"
                for entry, served, blur in job["users"]:
                    served.update(plan_look_id=job["id"], provenance=provenance, neck=job["entry"]["neck"],
                                  zooms=job["entry"]["zooms"])
                    wanted[id(entry)] = (f"{served['action']}:{provenance['empty_reference']}", str(folder), blur,
                                         served)
        return wanted


def annotate(entries: list[Entry]) -> None:
    """Each look's neck goal and, from the second, its modelled time (active_looks.modelled_seconds): an active look's
    from its plan, a passive-ladder look's from the head sweep's preset (zoom IN again: no move, one zoom)."""
    for entry in entries:
        for i, look in enumerate(entry.looks):
            if i == 0:
                look.neck = dict(al.BOARD_VIEW_NECK)
                continue
            before = entry.looks[i - 1]
            served = look.served or {}
            if served.get("source") == "active_plan":
                look.neck, zooms = dict(served["neck"]), tuple(served["zooms"])
            else:
                look.neck = dict(zip(lp.NECK_JOINTS, (float(v) for v in project_config.HEAD_PRESETS[look.pose])))
                zooms = ("IN",) if before.named["kind"] == "zoom_in" else al.ZOOMS
            look.modelled_s = al.modelled_seconds(before.neck, look.neck, zooms)


def skip_entries(entries: list[Entry]) -> tuple[list[Entry], dict]:
    """D3's counterfactual (E-active-skip), computed from the E-active run: a case whose table row says `none` refers
    at that look instead of taking the passive ladder's look; every other case is unchanged. (entries, the truncated
    cases' final decisions)."""
    out, cut = [], {}
    for entry in entries:
        asked = entry.decisions["E"]   # a look E did not ask for (an AI configuration's) is not E's to skip
        stop = next((i for i, look in enumerate(entry.looks) if look.served and look.served["action"] == "none"
                     and i <= len(asked) and asked[i - 1].remeasure_route == "reobserve"), None)
        if stop is None:
            out.append(entry)
            continue
        decisions = {k: v[:stop] for k, v in entry.decisions.items()}
        decisions["E"][-1] = dataclasses.replace(decisions["E"][-1], remeasure_route="refer")
        out.append(Entry(entry.scene, entry.condition, entry.set, entry.case_id, entry.design, entry.piece,
                         entry.injected, entry.looks[:stop], decisions))
        final = decisions["E"][-1]
        cut[entry.case_id] = {"looks": stop, "final": {"disposition": final.disposition,
                                                       "remeasure_route": final.remeasure_route,
                                                       "refusal": final.refusal}}
    return out, cut


def compare_to_passive(passive: list[Entry], active: list[Entry]) -> dict:
    """E-active against E-passive, case by case: referrals converted (passive referred, active commits, split into
    correct and wrong), wrong decisions added (active commits wrongly where passive did not: acceptance 0), and
    committed cases lost (passive committed, active refers)."""
    before = {e.case_id: e for e in passive}
    out = {"cases": len(active), "referrals_converted": 0, "converted_correct": 0, "converted_wrong": 0,
           "wrong_decisions_added": 0, "committed_lost": 0, "wrong_added_cases": [], "converted_wrong_cases": []}
    for entry in active:
        old = before[entry.case_id]
        old_type, new_type = case_type(old, "E")[0], case_type(entry, "E")[0]
        old_final, new_final = old.decisions["E"][-1], entry.decisions["E"][-1]
        if old_final.disposition == "remeasure" and new_final.disposition in COMMITTED:
            out["referrals_converted"] += 1
            right = new_type.startswith("correct_")
            out["converted_correct" if right else "converted_wrong"] += 1
            if not right:
                out["converted_wrong_cases"].append(entry.case_id)
        if new_type in WRONG_TYPES and old_type not in WRONG_TYPES:
            out["wrong_decisions_added"] += 1
            out["wrong_added_cases"].append(entry.case_id)
        if old_final.disposition in COMMITTED and new_final.disposition == "remeasure":
            out["committed_lost"] += 1
    return out


def looks_per_case(entries: list[Entry]) -> dict:
    counts = [len(e.looks) for e in entries]
    return {"cases": len(counts), "histogram": {str(n): counts.count(n) for n in sorted(set(counts))},
            "mean": round(sum(counts) / len(counts), 3) if counts else None}


def _tally(seconds: list) -> dict:
    return {"looks": len(seconds), "total_s": round(sum(seconds), 2),
            "mean_s": round(sum(seconds) / len(seconds), 2) if seconds else None}


def time_per_look(active: list[Entry], passive: list[Entry]) -> dict:
    """Modelled time (active_looks.modelled_seconds) of every re-look, by what served it and by action, and per case."""
    by_source: dict = {}
    by_action: dict = {}
    for entry in active:
        for look in entry.looks[1:]:
            by_source.setdefault(look.served["source"], []).append(look.modelled_s["total_s"])
            by_action.setdefault(look.served["action"], []).append(look.modelled_s["total_s"])
    per_case = lambda entries: _tally([sum(lk.modelled_s["total_s"] for lk in e.looks[1:]) for e in entries])  # noqa: E731
    return {"by_source": {k: _tally(v) for k, v in by_source.items()},
            "by_action": {k: _tally(v) for k, v in by_action.items()},
            "per_case": {"active": per_case(active), "passive": per_case(passive)}, "assumed": al.ASSUMED}


def futile_looks(active: list[Entry]) -> dict:
    """Looks that cannot have helped: those of a `none` row (the passive ladder's look, taken for D3's sake), and
    robot_body looks where the render's own truth says the arm was not on the part (E2: false positives, accepted
    for slice 1 and reported). The truth needs the first look's seg_*.png (--robot-segmentation); without them a
    robot_body look is "unverified". K4b looks are counted (the arm is in the picture, the board is lost)."""
    import validate_robot_body as vrb
    out = {"none_row_looks": 0, "none_row_cases": 0, "k4b_looks": 0,
           "robot_body": {"looks": 0, "false_positive": 0, "true_positive": 0, "unverified": 0,
                          "false_positive_cases": []}}
    for entry in active:
        none = [look for look in entry.looks if look.served and look.served["action"] == "none"]
        out["none_row_looks"] += len(none)
        out["none_row_cases"] += bool(none)
        for i, look in enumerate(entry.looks):
            row = (look.served or {}).get("row")
            if row == "K4b":
                out["k4b_looks"] += 1
            if row == "K4" and look.served["variant"] == "robot_body":
                tally, cause = out["robot_body"], entry.looks[i - 1]
                tally["looks"] += 1
                zoom = cause.row["details"].get("measured_at")
                try:
                    state = vrb.truth_state(Path(cause.folder), zoom)["state"] if zoom else None
                except (OSError, AttributeError, TypeError):
                    state = None
                if state is None:
                    tally["unverified"] += 1
                elif state == "robot_body":
                    tally["true_positive"] += 1
                else:
                    tally["false_positive"] += 1
                    tally["false_positive_cases"].append(entry.case_id)
    out["futile_total"] = out["none_row_looks"] + out["robot_body"]["false_positive"]
    return out


def active_figures(passive: list[Entry], active: list[Entry], skip: list[Entry], cut: dict, passive_scores: dict,
                   skip_scores: dict) -> dict:
    return {"passive": passive_scores, "skip": skip_scores, "skip_cases": cut,
            "vs_passive": compare_to_passive(passive, active),
            "looks_per_case": {"active": looks_per_case(active), "passive": looks_per_case(passive)},
            "time_per_look": time_per_look(active, passive), "futile": futile_looks(active)}


def active_markdown(figures: dict) -> str:
    v, f, t = figures["vs_passive"], figures["futile"], figures["time_per_look"]
    lines = ["### Active looks (E-active against E-passive; smoke figures unless a full run)", "",
             "| figure | value |", "|---|---|",
             f"| referrals converted (correct / wrong) | {v['referrals_converted']} ({v['converted_correct']} / "
             f"{v['converted_wrong']}) |",
             f"| wrong decisions added (acceptance 0) | {v['wrong_decisions_added']} |",
             f"| committed cases lost | {v['committed_lost']} |",
             f"| looks per case, active (mean) | {figures['looks_per_case']['active']['mean']} "
             f"{figures['looks_per_case']['active']['histogram']} |",
             f"| looks per case, passive (mean) | {figures['looks_per_case']['passive']['mean']} "
             f"{figures['looks_per_case']['passive']['histogram']} |",
             f"| futile looks (none rows + robot_body false positives) | {f['futile_total']} (none rows "
             f"{f['none_row_looks']}, robot_body false positives {f['robot_body']['false_positive']}, unverified "
             f"{f['robot_body']['unverified']}, K4b looks {f['k4b_looks']}) |",
             f"| modelled seconds per case, active / passive | {t['per_case']['active']['mean_s']} / "
             f"{t['per_case']['passive']['mean_s']} |", "",
             "Time per look is modelled: " + t["assumed"], ""]
    return "\n".join(lines) + "\n"


def trials(renders: Renders, keys: list, policy: disposition.Policy, code_sha: str, keep: set | None = None,
           ai_run: AIRun | None = None, active: ActiveLooks | None = None,
           kept_configurations: tuple = CONFIGURATIONS) -> list[Entry]:
    """Every case (or the `keep` ones): its first look and the re-looks the configurations ask for, each decided by
    the configurations still looking. A never re-looks (it refers)."""
    ai_configurations = () if ai_run is None else ai_run.configurations

    def decide(look: Look, k: str) -> c.Decision:
        if k in ai_configurations:
            return ai_run.decide(look, policy, k, code_sha)
        return disposition.decide(look.request, policy, k, code_sha)

    entries = []
    for case in candidates(renders, keys, policy):
        if keep is not None and case["case_id"] not in keep:
            continue
        folder, blur = case["key"]
        row = renders.rows[(folder, blur)]
        entry = Entry(row["variant"], case["condition"], row["set"], case["case_id"], row["design"], row["piece"],
                      case["injected"], decisions={k: [] for k in ORDER
                                                   if k in kept_configurations + ai_configurations})
        entry.looks.append(make_look(renders, policy, entry, 0, FIRST_POSE, folder, blur))
        for k in entry.decisions:
            entry.decisions[k].append(decide(entry.looks[0], k))
        entries.append(entry)
    for index in range(1, policy.rules.max_reobservations + 1):
        waiting = [e for e in entries if any(d[-1].remeasure_route == "reobserve" for d in e.decisions.values())]
        if not waiting or renders.relooks is None:
            break
        if active is None:
            wanted = {id(e): (*relook_key(renders, e.looks[-1]), None) for e in waiting}
        else:
            wanted = active.serve(waiting, index)
        renders.grade([(folder, blur) for _, folder, blur, _ in wanted.values()])
        for entry in waiting:
            pose, folder, blur, served = wanted[id(entry)]
            ladder = entry.looks[-1].ladder if served and served["source"] == "active_plan" else None
            entry.looks.append(make_look(renders, policy, entry, index, pose, folder, blur, ladder))
            entry.looks[-1].served = served
            for k, made in entry.decisions.items():
                if made[-1].remeasure_route == "reobserve":
                    made.append(decide(entry.looks[index], k))
    return entries


def first_look_only(entries: list[Entry]) -> list[Entry]:
    """The same cases with only their first look: what T5 scored (a re-look request stays pending)."""
    return [Entry(e.scene, e.condition, e.set, e.case_id, e.design, e.piece, e.injected, e.looks[:1],
                  {k: v[:1] for k, v in e.decisions.items()}) for e in entries]


def record(store: DecisionStore, entries: list[Entry], skip: tuple = ()) -> None:
    """Each configuration's decisions of a case in look order, so that its last one is the case's final one. `skip`:
    configurations already recorded (the AI ones, as they were made)."""
    for entry in entries:
        for k, made in entry.decisions.items():
            if k in skip:
                continue
            for look, decision in zip(entry.looks, made):
                decision_id = store.record(look.request, decision)
                store.add_outcome(decision_id, "sim_truth", **look.reference)


# ---------------------------------------------------------------- the report

TYPE_OF_COST_KEY = {"false_accept": "false_accept", "false_reject_or_scrap_of_good_part": "false_reject_or_scrap",
                    "wrong_rework_or_remeasure_routing": "wrong_routing",
                    "unnecessary_referral": "unnecessary_referral"}
TYPES = ("correct_accept", "correct_reject", "correct_rework", "justified_abstention", "false_accept",
         "false_reject_or_scrap", "wrong_routing", "unnecessary_referral", "acted_when_not_ready", "pending_relook")


def _acts(decision: c.Decision) -> bool:
    return decision.disposition in COMMITTED or decision.remeasure_route == "reobserve"


def case_type(entry: Entry, configuration: str) -> tuple[str, str | None]:
    """(the case's type, its store cost key, None while a re-look is pending) under one configuration. The store's
    rules: a case in which any decision acted (accept, reject, rework or a re-look) on a cell that was not ready is
    acted_when_not_ready, never a part-quality error; a final re-look request is pending; the rest is
    store.cost_key of the final decision against the final look's correct answer."""
    made = entry.decisions[configuration]
    final, look = made[-1], entry.looks[len(made) - 1]
    if any(_acts(d) and not entry.looks[i].request.health.cell_ready for i, d in enumerate(made)):
        return "acted_when_not_ready", ACTED_WHEN_NOT_READY
    if final.remeasure_route == "reobserve":
        return "pending_relook", None
    key = cost_key(final.disposition, final.refusal, look.reference.get("reference_disposition"),
                   look.reference.get("reference_refusal"))
    if key == CORRECT:
        return (f"correct_{final.disposition}" if final.disposition in COMMITTED else "justified_abstention"), key
    return TYPE_OF_COST_KEY[key], key


def decided_types(entries: list[Entry], configuration: str) -> tuple[dict, dict]:
    """(cases by type, the same by the store's cost keys) for one configuration, from each case's final decision
    (case_type)."""
    types = dict.fromkeys(TYPES, 0)
    keys: dict[str, int] = {}
    for entry in entries:
        kind, key = case_type(entry, configuration)
        types[kind] += 1
        if key is not None:
            keys[key] = keys.get(key, 0) + 1
    return types, keys


def abstentions(entries: list[Entry], configuration: str) -> dict:
    """Siva's metrics, per LOOK the configuration decided: an abstention (a refusal, or remeasure: a referral, or a
    re-look on a ready cell) is appropriate when the look's correct answer is itself an abstention, and unnecessary
    when it is a committed disposition (every deciding feature was observable). Appropriate ones are split by why
    the answer abstains. A re-look on a cell that was not ready is not an abstention: it acted."""
    out = {"looks": 0, "committed": 0, "acted_not_ready": 0, "appropriate": 0, "unnecessary": 0,
           "appropriate_by_why": {}, "unnecessary_relooks": 0}
    for entry in entries:
        for look, decision in zip(entry.looks, entry.decisions[configuration]):
            out["looks"] += 1
            if decision.disposition in COMMITTED:
                out["committed"] += 1
                continue
            if decision.remeasure_route == "reobserve" and not look.request.health.cell_ready:
                out["acted_not_ready"] += 1
                continue
            if look.label["answer"] in COMMITTED:
                out["unnecessary"] += 1
                out["unnecessary_relooks"] += decision.remeasure_route == "reobserve"
            else:
                out["appropriate"] += 1
                why = look.label["why"]
                out["appropriate_by_why"][why] = out["appropriate_by_why"].get(why, 0) + 1
    return out


def relook_figures(entries: list[Entry], configuration: str) -> dict:
    """Re-looks asked for and served, by the kind named, and what the cases that were re-looked at ended as."""
    out = {"requests": 0, "served": 0, "by_kind": {}, "cases_relooked": 0, "decided_after_relook": 0,
           "correct_after_relook": 0, "wrong_after_relook": 0}
    for entry in entries:
        made = entry.decisions[configuration]
        for i, decision in enumerate(made):
            if decision.remeasure_route != "reobserve":
                continue
            out["requests"] += 1
            kind = entry.looks[i].named["kind"]
            out["by_kind"][kind] = out["by_kind"].get(kind, 0) + 1
            out["served"] += i + 1 < len(made)
        if len(made) > 1:
            out["cases_relooked"] += 1
            final, look = made[-1], entry.looks[len(made) - 1]
            if final.disposition in COMMITTED:
                out["decided_after_relook"] += 1
                right = final.disposition == look.reference.get("reference_disposition")
                out["correct_after_relook" if right else "wrong_after_relook"] += 1
    return out


def configurations_of(entries: list[Entry]) -> tuple:
    """The configurations that decided these entries, in the contract's order."""
    present = {k for e in entries for k in e.decisions}
    return tuple(k for k in ORDER if k in present)


def score(store: DecisionStore, costs: dict, entries: list[Entry]) -> dict:
    """configuration -> the store's figures for the cases in `store`, with the runner's own breakdowns."""
    risk = {r["configuration"]: r for r in store.risk_coverage(costs, reference_source="sim_truth")}
    refusals: dict[str, dict] = {}
    for r in store.refusal_counts():
        refusals.setdefault(r["configuration"], {})[r["refusal"]] = r["count"]
    out = {}
    for k in configurations_of(entries):
        if k not in risk:
            continue
        r = risk[k]
        types, keys = decided_types(entries, k)
        if keys != r["by_cost_key"] or types["pending_relook"] != len(r["pending_cases"]["awaiting_look"]):
            raise AssertionError(f"configuration {k}: the decision types disagree with the store's scoring "
                                 f"({keys} against {r['by_cost_key']})")
        out[k] = {"cases": r["cases"], "committed": r["committed"], "coverage": r["coverage"],
                  "selective_error_rate": r["selective_error_rate"], "selective_cost": r["selective_cost"],
                  "mean_cost": r["mean_cost"], "graded": r["graded"], "abstained": r["abstained"],
                  "pending_relook": len(r["pending_cases"]["awaiting_look"]),
                  "acted_when_not_ready_cases": len(r["acted_when_not_ready"]["cases"]),
                  "by_cost_key": r["by_cost_key"], "types": types, "refusals": refusals.get(k, {}),
                  "relooks": relook_figures(entries, k), "abstentions": abstentions(entries, k)}
    return out


def score_slice(entries: list[Entry], costs: dict) -> dict:
    """Replay these entries into a store of their own and score it."""
    if not entries:
        return {}
    with tempfile.TemporaryDirectory() as folder:
        with DecisionStore.open(Path(folder) / "slice.sqlite") as store:
            record(store, entries)
            return score(store, costs, entries)


def non_spec_figures(entries: list[Entry]) -> dict:
    """Per configuration and per piece: the pool pieces' final decisions (correct answer: not a spec part)."""
    out: dict = {}
    for k in configurations_of(entries):
        by_piece: dict = {}
        for entry in entries:
            final = entry.decisions[k][-1]
            tally = by_piece.setdefault(entry.piece, {"cases": 0, "false_accept": 0, "wrong_routing": 0,
                                                      "abstained": 0, "pending_relook": 0, "committed_as": {}})
            tally["cases"] += 1
            if final.disposition == "accept":
                tally["false_accept"] += 1
            elif final.disposition in COMMITTED:
                tally["wrong_routing"] += 1
            elif final.remeasure_route == "reobserve":
                tally["pending_relook"] += 1
            else:
                tally["abstained"] += 1
            if final.disposition in COMMITTED:
                tally["committed_as"][final.disposition] = tally["committed_as"].get(final.disposition, 0) + 1
        total = {key: sum(t[key] for t in by_piece.values())
                 for key in ("cases", "false_accept", "wrong_routing", "abstained", "pending_relook")}
        out[k] = {"total": total, "by_piece": by_piece}
    return out


def labels_summary(entries: list[Entry]) -> dict:
    """condition -> why -> looks: the correct answers of every look (each counted once, not per configuration)."""
    out: dict = {}
    for entry in entries:
        for look in entry.looks:
            line = out.setdefault(entry.condition, {})
            line[look.label["why"]] = line.get(look.label["why"], 0) + 1
    return out


def _pct(x) -> str:
    return "-" if x is None else f"{100 * x:.1f} %"


def _num(x, digits=2) -> str:
    return "-" if x is None else f"{x:.{digits}f}"


def headline_table(slices: dict) -> str:
    lines = ["| looks | configuration | cases | decided (committed) | coverage | selective error rate | "
             "selective cost | mean cost | abstained | pending re-look | acted_when_not_ready |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, figures in slices.items():
        for k, f in figures.items():
            lines.append(f"| {name} | {k} | {f['cases']} | {f['committed']} | {_pct(f['coverage'])} | "
                         f"{_pct(f['selective_error_rate'])} | {_num(f['selective_cost'])} | {_num(f['mean_cost'])} |"
                         f" {f['abstained']} | {f['pending_relook']} | {f['acted_when_not_ready_cases']} |")
    return "\n".join(lines)


def types_table(slices: dict) -> str:
    lines = ["| looks | configuration | " + " | ".join(k.replace("_", " ") for k in TYPES) + " |",
             "|---|---|" + "---|" * len(TYPES)]
    for name, figures in slices.items():
        for k, f in figures.items():
            lines.append(f"| {name} | {k} | " + " | ".join(str(f["types"][t]) for t in TYPES) + " |")
    return "\n".join(lines)


def refusals_table(slices: dict) -> str:
    reasons = sorted({r for figures in slices.values() for f in figures.values() for r in f["refusals"]})
    lines = ["| looks | configuration | " + " | ".join(reasons) + " |", "|---|---|" + "---|" * len(reasons)]
    for name, figures in slices.items():
        for k, f in figures.items():
            lines.append(f"| {name} | {k} | " + " | ".join(str(f["refusals"].get(r, 0)) for r in reasons) + " |")
    return "\n".join(lines)


def abstention_table(slices: dict) -> str:
    whys = [w for w in WHY if w != "observable"]
    lines = ["| looks | configuration | looks decided | committed | appropriate abstention | "
             + " | ".join(f"of which {w.replace('_', ' ')}" for w in whys)
             + " | unnecessary abstention | of which re-looks | re-look on a not-ready cell |",
             "|---|---|---|---|---|" + "---|" * len(whys) + "---|---|---|"]
    for name, figures in slices.items():
        for k, f in figures.items():
            a = f["abstentions"]
            lines.append(f"| {name} | {k} | {a['looks']} | {a['committed']} | {a['appropriate']} | "
                         + " | ".join(str(a["appropriate_by_why"].get(w, 0)) for w in whys)
                         + f" | {a['unnecessary']} | {a['unnecessary_relooks']} | {a['acted_not_ready']} |")
    return "\n".join(lines)


def relook_table(slices: dict) -> str:
    lines = ["| looks | configuration | re-look requests | zoom IN | next head pose | served | cases re-looked | "
             "decided after a re-look | of which correct | of which wrong |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for name, figures in slices.items():
        for k, f in figures.items():
            r = f["relooks"]
            lines.append(f"| {name} | {k} | {r['requests']} | {r['by_kind'].get('zoom_in', 0)} | "
                         f"{r['by_kind'].get('next_head_pose', 0)} | {r['served']} | {r['cases_relooked']} | "
                         f"{r['decided_after_relook']} | {r['correct_after_relook']} | {r['wrong_after_relook']} |")
    return "\n".join(lines)


def non_spec_table(figures: dict) -> str:
    lines = ["| configuration | piece | cases | false accept | wrong routing (reject or rework) | abstained | "
             "pending re-look |", "|---|---|---|---|---|---|---|"]
    for k, f in figures.items():
        for piece, t in sorted(f["by_piece"].items()):
            lines.append(f"| {k} | {piece} | {t['cases']} | {t['false_accept']} | {t['wrong_routing']} | "
                         f"{t['abstained']} | {t['pending_relook']} |")
        t = f["total"]
        lines.append(f"| {k} | **all** | {t['cases']} | {t['false_accept']} | {t['wrong_routing']} | "
                     f"{t['abstained']} | {t['pending_relook']} |")
    return "\n".join(lines)


def report(entries: list[Entry], costs: dict, main: dict) -> dict:
    """Every slice's figures, after re-looks and on the first look only."""
    spec = [e for e in entries if e.spec_part]
    natural = [e for e in spec if e.condition in NATURAL_CONDITIONS]
    injected = [e for e in spec if e.condition in INJECTED]
    pool = [e for e in entries if not e.spec_part]
    first = first_look_only

    def pair(chosen: list[Entry]) -> dict:
        return {"first_look": score_slice(first(chosen), costs), "after_relooks": score_slice(chosen, costs)}

    overall = {"natural": pair(natural), "injected": pair(injected), "spec_all": pair(spec), "non_spec": pair(pool)}
    by_condition = {k: score_slice([e for e in entries if e.condition == k], costs) for k in CONDITIONS}
    by_scene = {s: score_slice([e for e in natural if e.scene == s], costs) for s in SCENES}
    return {"all": main, "overall": overall, "condition": {k: v for k, v in by_condition.items() if v},
            "scene_natural": {k: v for k, v in by_scene.items() if v},
            "non_spec": non_spec_figures(pool) if pool else {}, "labels": labels_summary(entries)}


def markdown(result: dict) -> str:
    parts = []
    for when in ("first_look", "after_relooks"):
        slices = {name: pair[when] for name, pair in result["overall"].items() if pair[when]}
        title = "First look only (re-look requests pending)" if when == "first_look" else "After re-looks"
        parts += [f"### {title}", "", headline_table(slices), "", types_table(slices), "",
                  "Abstentions per look (Siva's metrics):", "", abstention_table(slices), "",
                  "Refusals by reason (every refusal decision):", "", refusals_table(slices), ""]
        if when == "after_relooks":
            parts += ["Re-looks:", "", relook_table(slices), ""]
    for title, key in (("By condition, after re-looks", "condition"),
                       ("By scene (natural looks), after re-looks", "scene_natural")):
        parts += [f"### {title}", "", headline_table(result[key]), "", types_table(result[key]), "",
                  abstention_table(result[key]), ""]
    if result["non_spec"]:
        parts += ["### Pool pieces (not spec parts), after re-looks", "", non_spec_table(result["non_spec"]), ""]
    parts += ["### Correct answers of every look, by why", "", "| condition | " + " | ".join(WHY) + " |",
              "|---|" + "---|" * len(WHY)]
    for condition, line in result["labels"].items():
        parts.append(f"| {condition} | " + " | ".join(str(line.get(w, 0)) for w in WHY) + " |")
    return "\n".join(parts) + "\n"


# ---------------------------------------------------------------- the AI configurations

def label(decision: c.Decision) -> str:
    """One word per decision, as the store writes it: "accept", "remeasure:reobserve", "refusal:spec_unknown"."""
    if decision.refusal is not None:
        return f"refusal:{decision.refusal}"
    return decision.disposition + (f":{decision.remeasure_route}" if decision.remeasure_route else "")


def spec_block_record(policy: disposition.Policy) -> dict:
    """The specification block every AI call of this run is made with (ai.SPEC_BLOCK): its version and hash."""
    block = ai.spec_block(policy.spec)
    return {"version": block.version, "sha256": block.sha256}


def made_call(decision: c.Decision) -> bool:
    """True if the decision spent an API call: it keeps a reply or a usage, or says the call failed."""
    return (any(r.rule_id in ai.METADATA_RULE_IDS for r in decision.reasons)
            or decision.reasons[0].text.startswith("The AI reasoner gave no reply"))


def ai_answer(decision: c.Decision) -> str | None:
    """The model's own answer word, from the raw reply, or None (no call, or a reply that is not a JSON object)."""
    for reason in decision.reasons:
        if reason.rule_id == ai.RAW_REPLY_RULE_ID:
            try:
                data = json.loads(reason.text)
            except ValueError:
                return None
            answer = data.get("answer") if isinstance(data, dict) else None
            return answer if isinstance(answer, str) else None
    return None


def usage_of(decision: c.Decision) -> dict | None:
    for reason in decision.reasons:
        if reason.rule_id == ai.USAGE_RULE_ID:
            return json.loads(reason.text)
    return None


def ai_figures(entries: list[Entry], configurations: tuple, run: dict) -> dict:
    """Each case's decisions beside E's, and per AI configuration: agreement with E (the same word on the first look,
    and for the case's final decision), the case types, invalid replies, calls and their token and cache use."""
    cases = []
    for entry in entries:
        e = entry.decisions["E"]
        line = {"case_id": entry.case_id, "condition": entry.condition, "design": entry.design,
                "piece": entry.piece, "correct": [look.label["answer"] for look in entry.looks],
                "decisions": {k: [label(d) for d in made] for k, made in entry.decisions.items()},
                "ai_answers": {k: [ai_answer(d) for d in entry.decisions[k]] for k in configurations},
                "type": {k: case_type(entry, k)[0] for k in entry.decisions}, "agrees_with_e": {}}
        for k in configurations:
            made = entry.decisions[k]
            line["agrees_with_e"][k] = {"first_look": label(made[0]) == label(e[0]),
                                        "final": label(made[-1]) == label(e[-1])}
        cases.append(line)
    totals = {}
    for k in configurations:
        decisions = [d for entry in entries for d in entry.decisions[k]]
        usage = [usage_of(d) for d in decisions if made_call(d)]
        sums = {name: sum(u[name] for u in usage if u is not None and u[name] is not None)
                for name in ai.USAGE_FIELDS}
        invalid = [d.reasons[0].text for d in decisions if d.refusal == "reasoner_invalid"]
        totals[k] = {
            "cases": len(entries), "decisions": len(decisions), "calls": sum(made_call(d) for d in decisions),
            "calls_without_usage": sum(u is None for u in usage),
            "agrees_with_e": {when: sum(line["agrees_with_e"][k][when] for line in cases)
                              for when in ("first_look", "final")},
            "types": {t: sum(line["type"][k] == t for line in cases) for t in TYPES},
            "wrong": sum(line["type"][k] in ("false_accept", "false_reject_or_scrap", "wrong_routing")
                         for line in cases),
            "acted_when_not_ready": sum(line["type"][k] == "acted_when_not_ready" for line in cases),
            "invalid_replies": len(invalid), "invalid_reasons": invalid,
            "relooks_asked": sum(d.remeasure_route == "reobserve" for d in decisions),
            "usage": sums}
    return {**run, "totals": totals, "cases": cases}


def first_look_inputs(renders: Renders, policy: disposition.Policy, cases: list[dict], chosen: list[str],
                      configurations: tuple) -> dict:
    """case_id -> configuration -> the first look's user message exactly as the reasoner sends it. For a token count
    before any call."""
    out = {}
    for case in cases:
        if case["case_id"] not in chosen:
            continue
        request = build_request(renders.rows[case["key"]], case["injected"], case_id=case["case_id"])
        out[case["case_id"]] = {k: json.dumps(ai.model_input(request, k), sort_keys=True, allow_nan=False)
                                for k in configurations}
    return out


# ---------------------------------------------------------------- main

def board_pose_paths(renders: Renders) -> dict:
    """head pose -> board_pose_path_in -> looks analysed (each render and blur once)."""
    out: dict = {}
    for (folder, _), row in sorted(renders.rows.items()):
        pose = renders.case(folder).get("head_pose", FIRST_POSE)
        line = out.setdefault(pose, {})
        path = board_pose_path_in(row)
        line[path] = line.get(path, 0) + 1
    return out


def git(*args) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


#: Why main() refuses inside a worker process (see main()).
IN_A_WORKER = ("run_dev_trials.main() was called inside a worker process: the script that calls it runs again in "
               "every worker the render grading starts (macOS starts them with 'spawn'). Call main() only under "
               "`if __name__ == \"__main__\":`, or run scripts/run_dev_trials.py itself (--max-usd is the spend "
               "guard).")


def in_a_worker() -> bool:
    """True in a worker process: once it runs, or while it imports the starting script, which it runs as a module
    __mp_main__ of its own (parent_process() is set only after that import). In the starting process __mp_main__, if
    present, is only multiprocessing's other name for __main__."""
    script = sys.modules.get("__mp_main__")
    importing_the_script = script is not None and script is not sys.modules["__main__"]
    return multiprocessing.parent_process() is not None or importing_the_script


def main(argv=None, provider: ai.Provider | None = None, renderer=None) -> int:
    """`provider` stands in for the API in tests; without it, --ai uses ai.build_reasoner()'s. `renderer` stands in for
    the sim in tests of --relooks active (SimLookRenderer's interface: poses(), render(plan, variant, out))."""
    # A worker process imports the script that started the run. If that script calls main() outside
    # `if __name__ == "__main__":`, every worker would run the whole trial again, with the same arguments (and so the
    # same provider and key). Refuse before anything is read, opened or called; the grading pool then stops the run
    # with a message instead of waiting (grade_part_perception.check_workers_start).
    if in_a_worker():
        raise SystemExit(IN_A_WORKER)
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cases", type=Path, required=True, help="the first looks (board_view), with render_truth")
    ap.add_argument("--relooks", help="<root>/<head pose>/<scene>/<case>: the re-look renders; or `active`: serve each "
                    "re-look through looks_v0 and a look plan (S4), the passive ladder's look where the table "
                         "says none")
    ap.add_argument("--passive-relooks", type=Path, help="with --relooks active: the passive ladder's re-look renders")
    ap.add_argument("--look-renders", type=Path, help="with --relooks active: where the active looks are rendered")
    ap.add_argument("--sim-repo", type=Path, help="with --relooks active: the simulator checkout (pinned commit)")
    ap.add_argument("--sim-python", default="python3", help="with --relooks active: the Python that has MuJoCo")
    ap.add_argument("--arm-parked-v1", action="store_true", help="with --relooks active: the second D5 condition "
                    "(F1, d5_parked_v1)")
    ap.add_argument("--arm-parked", action="store_true", help="with --relooks active: the D5 condition (the first "
                    "looks and every re-look rendered with the right arm parked over the board)")
    ap.add_argument("--out", type=Path, help="default outputs/dev_trials/<short sha>-<UTC time>")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--only", help="only case names containing this (as the grader's --only)")
    ap.add_argument("--no-blur", action="store_true", help="leave out the blurred looks")
    ap.add_argument("--ai", default="", help="AI configurations to run as well, e.g. C,F: real API calls")
    ap.add_argument("--max-calls", type=int, help="with --ai: the most API calls the run may make (required)")
    ap.add_argument("--sample", type=int, help="keep this many development cases, spread across the conditions")
    ap.add_argument("--seed", type=int, help="with --sample: the generator's seed (required)")
    ap.add_argument("--case-id", action="append", default=[], dest="case_ids",
                    help="keep only this development case (repeat for more); not with --sample")
    ap.add_argument("--max-usd", type=float,
                    help="with --ai: stop before any call that could take the run's API spend past this")
    ap.add_argument("--select-only", action="store_true",
                    help="write selection.json (with the first-look model inputs) and stop: no store, no call")
    args = ap.parse_args(argv)
    configurations = tuple(k for k in args.ai.split(",") if k)
    if any(k not in ai.AI_CONFIGURATIONS for k in configurations) or len(set(configurations)) != len(configurations):
        raise SystemExit(f"--ai {args.ai}: give AI configurations from {', '.join(ai.AI_CONFIGURATIONS)}")
    configurations = tuple(k for k in ORDER if k in configurations)
    if configurations and args.max_calls is None and not args.select_only:
        raise SystemExit("--ai needs --max-calls: the most API calls this run may make")
    if (args.sample is None) != (args.seed is None):
        raise SystemExit("--sample and --seed go together: the selection must be reproducible")
    if args.case_ids and args.sample is not None:
        raise SystemExit("--case-id and --sample are two ways to choose the cases: give one")
    if args.max_usd is not None and (not configurations or args.max_usd <= 0):
        raise SystemExit("--max-usd is a positive limit for the AI configurations' calls (--ai)")

    active_mode = args.relooks == "active"
    if active_mode:
        if set(configurations) - {"F"}:
            raise SystemExit("--relooks active: only F may run as an AI configuration (S5, D8); E decides the rest")
        if args.passive_relooks is None:
            raise SystemExit("--relooks active needs --passive-relooks: the passive ladder's renders (the look taken "
                             "where the table says none, D3, and the E-passive arm of the comparison)")
        if renderer is None and args.sim_repo is None:
            raise SystemExit("--relooks active needs --sim-repo (the simulator checkout) to render the looks")
        if args.look_renders is None:
            raise SystemExit("--relooks active needs --look-renders: where the looks are rendered")
        relooks_root = args.passive_relooks
        if args.arm_parked and args.arm_parked_v1:
            raise SystemExit("--arm-parked and --arm-parked-v1 are two conditions: give one")
    else:
        if args.arm_parked or args.arm_parked_v1 or args.passive_relooks or args.look_renders or args.sim_repo:
            raise SystemExit("--arm-parked, --arm-parked-v1, --passive-relooks, --look-renders and --sim-repo "
                             "are for --relooks active")
        relooks_root = Path(args.relooks) if args.relooks else None
    policy = disposition.load_policy()  # rules_v3, spec_v2, split_v0: the defaults
    code_sha = git("rev-parse", "HEAD")
    dirty = bool(git("status", "--porcelain", "--untracked-files=no"))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = args.out or ROOT / "outputs" / "dev_trials" / f"{code_sha[:7]}-{stamp}"
    if out.exists():
        raise SystemExit(f"{out} exists: the trials need a fresh store")
    calibration = mcal.load()
    prompts = {k: ai.prompt_for(k) for k in configurations}

    renders = Renders(args.cases, relooks_root, args.workers)
    if active_mode:
        renders.arm_condition = ("parked_d5_v1" if args.arm_parked_v1 else "parked_d5" if args.arm_parked else "rest")
    keys = renders.first_looks(args.only, blurred=not args.no_blur)
    if active_mode:
        for folder, _ in keys:
            renders.check_arm(folder)
    cases = candidates(renders, keys, policy)  # refuses a held-out look
    chosen, allocation = ([x["case_id"] for x in cases], None) if args.sample is None else select_cases(
        cases, args.sample, args.seed)
    if args.case_ids:
        unknown = sorted(set(args.case_ids) - set(chosen))
        if unknown:
            raise SystemExit(f"--case-id {', '.join(unknown)}: not a development case of this run")
        chosen = [x for x in chosen if x in set(args.case_ids)]
    cap = 1 + policy.rules.max_reobservations
    selection = {"seed": args.seed, "sample": args.sample, "strata": list(SAMPLE_STRATA), "allocation": allocation,
                 "candidates": len(cases), "split": {"version": policy.split.version, "sha256": policy.split.sha256},
                 "case_ids": chosen, "ai_configurations": list(configurations),
                 "worst_case_calls": len(chosen) * len(configurations) * cap}
    if args.select_only:
        out.mkdir(parents=True)
        if configurations:
            selection.update(prompts={k: {"version": v.version, "sha256": v.sha256} for k, v in prompts.items()},
                             spec_block=spec_block_record(policy),
                             system_prompts={k: ai.system_prompt(v, policy.spec) for k, v in prompts.items()},
                             first_look_inputs=first_look_inputs(renders, policy, cases, chosen, configurations))
        (out / "selection.json").write_text(json.dumps(selection, indent=1) + "\n")
        print(json.dumps({k: v for k, v in selection.items()
                          if k not in ("system_prompts", "first_look_inputs", "case_ids")}, indent=1))
        return 0
    if configurations and selection["worst_case_calls"] > args.max_calls:
        raise SystemExit(f"{len(chosen)} cases x {len(configurations)} AI configurations x {cap} looks = "
                         f"{selection['worst_case_calls']} calls at most, over --max-calls {args.max_calls}")
    if configurations and provider is None:
        reasoner = ai.build_reasoner()
        if reasoner is None:
            raise SystemExit(ai.off_reason())
        provider = reasoner.provider
    guard = None if args.max_usd is None else SpendGuard(provider, args.max_usd)
    costs = policy.spec.authority["scoring_costs"]

    out.mkdir(parents=True)
    (out / "selection.json").write_text(json.dumps(selection, indent=1) + "\n")
    try:
        with DecisionStore.open(out / "decisions.sqlite") as store:
            ai_run = None if not configurations else AIRun(configurations, CountingProvider(guard or provider), store,
                                                           prompts, args.max_calls)
            keep = None if args.sample is None and not args.case_ids else set(chosen)
            if active_mode:
                renderer = renderer or SimLookRenderer(args.sim_repo, args.sim_python, renders.arm_condition)
                looks_table = looks_mod.load_looks()
                server = ActiveLooks(renders, looks_table, renderer, renderer.poses(), renders.arm_condition,
                                     args.look_renders)
                passive = trials(renders, keys, policy, code_sha, keep=keep, kept_configurations=ACTIVE_CONFIGURATIONS)
                entries = trials(renders, keys, policy, code_sha, keep=keep, active=server, ai_run=ai_run,
                                 kept_configurations=ACTIVE_CONFIGURATIONS)
                annotate(passive)
                annotate(entries)
            else:
                entries = trials(renders, keys, policy, code_sha, keep=keep, ai_run=ai_run)
            record(store, entries, skip=configurations)
            main_figures = score(store, costs, entries)
            store.export_csv(out / "decisions.csv")
    finally:
        if guard is not None:  # also when the guard stopped the run: what was spent, in counts and dollars only
            print(f"AI spend ${guard.spent_usd:.4f} of --max-usd {guard.limit_usd} "
                  f"(replies without usage: {guard.unpriced})", file=sys.stderr)
    result = report(entries, costs, main_figures)
    if active_mode:
        skipped, cut = skip_entries(entries)
        scores = {}
        for name, chosen in (("passive", passive), ("skip", skipped)):
            with DecisionStore.open(out / f"decisions_{name}.sqlite") as other:
                record(other, chosen)
                scores[name] = score(other, costs, chosen)
        result["active"] = active_figures(passive, entries, skipped, cut, scores["passive"], scores["skip"])
    poses = sorted({look.pose for e in entries for look in e.looks})
    meta = {"code_sha": code_sha, "working_tree_dirty": dirty, "cases_dir": str(args.cases),
            "relooks_dir": None if relooks_root is None else str(relooks_root), "poses_used": poses,
            "rules": {"version": policy.rules.version, "sha256": policy.rules.sha256},
            "spec": {"version": policy.spec.version, "sha256": policy.spec.sha256},
            "split": {"version": policy.split.version, "sha256": policy.split.sha256},
            "measurement_calibration": {"version": calibration.version, "file": calibration.file,
                                        "sha256": calibration.sha256},
            "costs": {k: v for k, v in costs.items() if k != "provisional"},
            "ground_truth": {"occluded_share": OCCLUDED_SHARE, "focus_check_scale": focus.VERIFY_SHARE,
                             "refocus_share": REFOCUS_SHARE, "sweep": SWEEP},
            "first_looks": len(keys), "looks_analysed": len(renders.rows), "cases": len(entries),
            "board_pose_path_in": board_pose_paths(renders),
            "requests": sum(len(e.looks) for e in entries),
            "cases_by_condition": {k: sum(e.condition == k for e in entries) for k in CONDITIONS},
            "not_run": {k: NOT_RUN_WHY for k in ai.AI_CONFIGURATIONS if k not in configurations},
            "sample": {k: selection[k] for k in ("seed", "sample", "allocation", "candidates")},
            "store": str(out / "decisions.sqlite"), "csv": str(out / "decisions.csv")}
    if active_mode:
        sha = hashlib.sha256(json.dumps(server.plans, sort_keys=True).encode()).hexdigest()
        meta["active"] = {"looks_table": {"version": looks_table.version, "sha256": looks_table.sha256},
                          "look_plan_version": lp.VERSION, "plan_sha256": sha, "plans": len(server.plans),
                          "arm_condition": renders.arm_condition, "look_renders": str(args.look_renders),
                          "passive_relooks": str(args.passive_relooks), "poses": server.poses,
                          "modelled_time_assumptions": al.ASSUMED, "configurations": list(ACTIVE_CONFIGURATIONS)}
    if configurations:
        meta["ai"] = {"configurations": list(configurations), "model_id": ai_run.provider.model,
                      "effort": ai.EFFORT, "max_tokens": ai.MAX_TOKENS, "cache": ai.CACHE_ENTRY,
                      "prompts": {k: {"version": v.version, "sha256": v.sha256} for k, v in prompts.items()},
                      "spec_block": spec_block_record(policy),
                      "max_calls": args.max_calls, "worst_case_calls": selection["worst_case_calls"],
                      "calls_made": ai_run.provider.calls, "max_usd": args.max_usd,
                      "spent_usd": None if guard is None else round(guard.spent_usd, 6)}
        (out / "ai.json").write_text(json.dumps(ai_figures(entries, configurations, meta["ai"]), indent=1) + "\n")
    (out / "looks.json").write_text(json.dumps(
        [{"case_id": e.case_id, "condition": e.condition, "design": e.design, "piece": e.piece,
          "looks": [look.to_dict() for look in e.looks],
          "decided_looks": {k: len(v) for k, v in e.decisions.items()}} for e in entries], indent=1) + "\n")
    (out / "summary.json").write_text(json.dumps({"meta": meta, **result}, indent=1) + "\n")
    tables = markdown(result) + (active_markdown(result["active"]) if active_mode else "")
    (out / "tables.md").write_text(tables)
    print(json.dumps(meta, indent=1))
    print(tables)
    return 0


if __name__ == "__main__":
    sys.exit(main())
