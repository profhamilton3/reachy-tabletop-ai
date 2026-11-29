"""Development trials on the sim renders (#80): every look through analysis, a decision request and configurations
A, B and E, recorded with its correct answer in a fresh DecisionStore; re-looks served from offline renders.

    python scripts/run_dev_trials.py --cases <first looks> [--relooks <root>] [--out outputs/dev_trials/<name>]
                                     [--workers 6]

`--cases` is the #84 grading set as scripts/sim_render_part_cases.py writes it (<scene>/_empty, <scene>/<case>),
rendered from board_view WITH --segmentation (and --pool for the pool pieces): black, family, random2026 and
random7; upright, turned, lying and occluded looks, plus the blurred looks that scripts/grade_part_perception.py
makes of tall parts on black. `--relooks` holds the same cases rendered from the other head poses, one folder per
pose (<root>/<head pose>/<scene>/<case>). Each look is analysed exactly as the grader does
(grade_part_perception: the viewer's bundle code, part_perception.analyse with the sim measurement calibration,
sim_v2). Offline: no live sim, no network, no AI call, no motion.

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

Writes into `--out` (refused if it exists): decisions.sqlite (the store), decisions.csv (its export), looks.json
(every look: pose, blur, the re-look it names, its correct answer and why), summary.json and tables.md. The scoring
is the store's own (risk_coverage, refusal_counts, cost_key); a breakdown replays the same records into a store
holding only that slice. "First look" figures replay only each case's first look.
"""
from __future__ import annotations

import argparse
import json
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

from reachy_ai.perception import focus  # noqa: E402
from reachy_ai.perception import measurement_calibration as mcal  # noqa: E402
from reachy_ai.perception.procedures import REFOCUS_SHARE, SWEEP_PRESETS  # noqa: E402
from reachy_ai.reasoner import contract as c  # noqa: E402
from reachy_ai.reasoner import policy as disposition  # noqa: E402
from reachy_ai.reasoner.store import ACTED_WHEN_NOT_READY, COMMITTED, CORRECT, DecisionStore, cost_key  # noqa: E402

CONFIGURATIONS = ("A", "B", "E")
NOT_RUN = {"C": "AI reasoner (no API calls in this run)", "D": "AI reasoner (no API calls in this run)",
           "F": "AI reasoner (no API calls in this run)"}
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

    def to_dict(self) -> dict:
        return {"index": self.index, "pose": self.pose, "blur": self.blur, "request_id": self.request.request_id,
                "bundle_sha256": self.row["part_bundle_sha256"], "reference": self.reference, "label": self.label,
                "relook_named": self.named, "measured_at": self.row["details"].get("measured_at"),
                "board_pose_path_in": board_pose_path_in(self.row),
                "observed": {k: self.row["observation"][k] for k in ("kind", "height_mm", "width_mm", "hole",
                                                                     "orientation")},
                "flags": sorted(self.request.observation.sufficiency.raised())}  # as the request has them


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
        return str(folder)

    def _reference(self, variant_dir: Path) -> bytes:
        key = str(variant_dir)
        if key not in self._references:
            empty = json.loads((variant_dir / "_empty" / "case.json").read_text())
            self._references[key] = grader.bundle(variant_dir / "_empty", {**empty, "case": "empty"},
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
        jobs = [(folder, self._reference(Path(folder).parent), self.family_rgba, blur, self.calibrate)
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
              blur: float) -> Look:
    row = renders.rows[(folder, blur)]
    request = build_request(row, entry.injected, case_id=entry.case_id, count=index, pose=pose)
    reference, label = look_reference(policy.spec, row, renders.case(folder), renders.blur_ratios(folder, blur),
                                      entry.injected, index)
    return Look(index, pose, blur, folder, row, request, reference, label, relook_named(row, request, pose))


def relook_key(renders: Renders, look: Look) -> tuple[str, str, float]:
    """(pose, folder, blur) of the re-look `look` names. The blur stays only if the focus lock would not refocus."""
    pose = look.named["pose"]
    folder = renders.folder(pose, look.row["variant"], look.row["case"])
    blur = look.blur
    if blur and min(renders.blur_ratios(look.folder, blur).values()) < REFOCUS_SHARE:
        blur = 0.0
    return pose, folder, blur


def trials(renders: Renders, keys: list, policy: disposition.Policy, code_sha: str) -> list[Entry]:
    """Every case: its first look and the re-looks B and E ask for, each decided by the configurations still
    looking. A never re-looks (it refers)."""
    entries = []
    for folder, blur in keys:
        row = renders.rows[(folder, blur)]
        held = held_out_match(row, policy.split)
        if held is not None:
            raise SystemExit(f"{case_id_of(row)} matches the held-out entry {held} of {policy.split.version}: "
                             "development trials never run a held-out case")
        condition = condition_of(row)
        for injected in (None,) + (INJECTED if condition == "clear" else ()):
            entry = Entry(row["variant"], injected or condition, row["set"], case_id_of(row, injected),
                          row["design"], row["piece"], injected)
            entry.looks.append(make_look(renders, policy, entry, 0, FIRST_POSE, folder, blur))
            for k in CONFIGURATIONS:
                entry.decisions[k].append(disposition.decide(entry.looks[0].request, policy, k, code_sha))
            entries.append(entry)
    for index in range(1, policy.rules.max_reobservations + 1):
        waiting = [e for e in entries if any(d[-1].remeasure_route == "reobserve" for d in e.decisions.values())]
        if not waiting or renders.relooks is None:
            break
        wanted = {id(e): relook_key(renders, e.looks[-1]) for e in waiting}
        renders.grade([(folder, blur) for _, folder, blur in wanted.values()])
        for entry in waiting:
            pose, folder, blur = wanted[id(entry)]
            entry.looks.append(make_look(renders, policy, entry, index, pose, folder, blur))
            for k, made in entry.decisions.items():
                if made[-1].remeasure_route == "reobserve":
                    made.append(disposition.decide(entry.looks[index].request, policy, k, code_sha))
    return entries


def first_look_only(entries: list[Entry]) -> list[Entry]:
    """The same cases with only their first look: what T5 scored (a re-look request stays pending)."""
    return [Entry(e.scene, e.condition, e.set, e.case_id, e.design, e.piece, e.injected, e.looks[:1],
                  {k: v[:1] for k, v in e.decisions.items()}) for e in entries]


def record(store: DecisionStore, entries: list[Entry]) -> None:
    """Each configuration's decisions of a case in look order, so that its last one is the case's final one."""
    for entry in entries:
        for made in entry.decisions.values():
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


def decided_types(entries: list[Entry], configuration: str) -> tuple[dict, dict]:
    """(cases by type, the same by the store's cost keys) for one configuration, from each case's final decision.
    The store's rules: a case in which any decision acted (accept, reject, rework or a re-look) on a cell that was
    not ready is acted_when_not_ready, never a part-quality error; a final re-look request is pending; the rest is
    store.cost_key against the final look's correct answer."""
    types = dict.fromkeys(TYPES, 0)
    keys: dict[str, int] = {}
    for entry in entries:
        made = entry.decisions[configuration]
        final, look = made[-1], entry.looks[len(made) - 1]
        if any(_acts(d) and not entry.looks[i].request.health.cell_ready for i, d in enumerate(made)):
            types["acted_when_not_ready"] += 1
            keys[ACTED_WHEN_NOT_READY] = keys.get(ACTED_WHEN_NOT_READY, 0) + 1
            continue
        if final.remeasure_route == "reobserve":
            types["pending_relook"] += 1
            continue
        key = cost_key(final.disposition, final.refusal, look.reference.get("reference_disposition"),
                       look.reference.get("reference_refusal"))
        keys[key] = keys.get(key, 0) + 1
        if key == CORRECT:
            types[f"correct_{final.disposition}" if final.disposition in COMMITTED else "justified_abstention"] += 1
        else:
            types[TYPE_OF_COST_KEY[key]] += 1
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


def score(store: DecisionStore, costs: dict, entries: list[Entry]) -> dict:
    """configuration -> the store's figures for the cases in `store`, with the runner's own breakdowns."""
    risk = {r["configuration"]: r for r in store.risk_coverage(costs, reference_source="sim_truth")}
    refusals: dict[str, dict] = {}
    for r in store.refusal_counts():
        refusals.setdefault(r["configuration"], {})[r["refusal"]] = r["count"]
    out = {}
    for k in CONFIGURATIONS:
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
    for k in CONFIGURATIONS:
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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cases", type=Path, required=True, help="the first looks (board_view), with render_truth")
    ap.add_argument("--relooks", type=Path, help="<root>/<head pose>/<scene>/<case>: the re-look renders")
    ap.add_argument("--out", type=Path, help="default outputs/dev_trials/<short sha>-<UTC time>")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--only", help="only case names containing this (as the grader's --only)")
    ap.add_argument("--no-blur", action="store_true", help="leave out the blurred looks")
    args = ap.parse_args(argv)

    policy = disposition.load_policy()  # rules_v3, spec_v2, split_v0: the defaults
    code_sha = git("rev-parse", "HEAD")
    dirty = bool(git("status", "--porcelain", "--untracked-files=no"))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = args.out or ROOT / "outputs" / "dev_trials" / f"{code_sha[:7]}-{stamp}"
    if out.exists():
        raise SystemExit(f"{out} exists: the trials need a fresh store")
    calibration = mcal.load()

    renders = Renders(args.cases, args.relooks, args.workers)
    keys = renders.first_looks(args.only, blurred=not args.no_blur)
    entries = trials(renders, keys, policy, code_sha)
    costs = policy.spec.authority["scoring_costs"]

    out.mkdir(parents=True)
    with DecisionStore.open(out / "decisions.sqlite") as store:
        record(store, entries)
        main_figures = score(store, costs, entries)
        store.export_csv(out / "decisions.csv")
    result = report(entries, costs, main_figures)
    poses = sorted({look.pose for e in entries for look in e.looks})
    meta = {"code_sha": code_sha, "working_tree_dirty": dirty, "cases_dir": str(args.cases),
            "relooks_dir": None if args.relooks is None else str(args.relooks), "poses_used": poses,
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
            "not_run": NOT_RUN, "store": str(out / "decisions.sqlite"), "csv": str(out / "decisions.csv")}
    (out / "looks.json").write_text(json.dumps(
        [{"case_id": e.case_id, "condition": e.condition, "design": e.design, "piece": e.piece,
          "looks": [look.to_dict() for look in e.looks],
          "decided_looks": {k: len(v) for k, v in e.decisions.items()}} for e in entries], indent=1) + "\n")
    (out / "summary.json").write_text(json.dumps({"meta": meta, **result}, indent=1) + "\n")
    (out / "tables.md").write_text(markdown(result))
    print(json.dumps(meta, indent=1))
    print(markdown(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
