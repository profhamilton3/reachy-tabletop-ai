"""looks_v0: which aimed re-look to take for a `remeasure`/`reobserve` decision (#129, active vision slice 1).

A pure function. It reads the decision's first rule id, the request's sufficiency flags and a few facts from the
analyser's details (S1's causes, where the part was measured, the orientation, any missing measurement), and returns
a `Look`: an action (none, fresh, close, reframe) and the row that chose it. The first matching row wins. It commands
nothing and imports no robot code: a later slice turns a Look into a pose.

Row conditions live here; each row's look, the version and the second-look escalation live in
config/disposition/looks_v0.yaml, whose sha256 (`Looks.sha256`) is recorded with every run and joins the policy
freeze (D7). Configurations C and D pass `rule_id=None`: their rows key on the flags and the observation instead.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from reachy_ai.reasoner import contract as c
from reachy_ai.reasoner import policy as p

LOOKS_DIR = p.POLICY_DIR
LOOKS_FILE = "looks_v0.yaml"
ACTIONS = ("none", "fresh", "close", "reframe")

#: Each row's variants: what the table's `looks` mapping must name, no more and no less.
VARIANTS = {
    "K1": ("default",), "K2": ("default",), "K3": ("default",),
    "K4": ("frame_edge", "robot_body"), "K4b": ("default",), "K5": ("default",),
    "K6": ("top_face_out_of_picture", "orientation_not_upright"),
    "K7": ("default",), "K8": ("default",),
    "K9": ("lying_or_rotated", "unknown"), "K10": ("default",), "K11": ("default",),
    "K12": ("measured_at_in", "measured_at_out_only"), "K13": ("default",), "K14": ("default",),
}
ESCALATION_FROM = ("close", "reframe")


class LooksError(ValueError):
    """A look table that cannot be used."""


@dataclass(frozen=True)
class LookFacts:
    """What the selector reads besides the rule id and the flags (none of it is in the contract)."""
    measured_at: Optional[str]                       # "IN", "OUT" or None
    orientation: str                                 # the observation's orientation
    missing: tuple = ()                              # missing measurements, for configurations C and D
    causes: dict = field(default_factory=dict)       # flag -> frozenset of the analyser's cause codes
    board_lost_under_arm: bool = False               # K4b: no board pose in an eye while the arm covers its region


@dataclass(frozen=True)
class Look:
    action: str
    row: str
    variant: str
    escalated: bool = False


@dataclass(frozen=True)
class Looks:
    version: str
    rows: dict          # row id -> {variant: action}
    escalation: dict    # action -> action
    sha256: str


def load_looks(directory: Path | str = LOOKS_DIR, file: str = LOOKS_FILE) -> Looks:
    path = Path(directory) / file
    try:
        data, sha = p._read(path)
        w = path.name
        p._keys(w, data, ("version", "frozen", "rows", "escalation"))
        p._require(data["version"] == "looks_v0", w, "version must be looks_v0")
        p._require(isinstance(data["frozen"], bool), w, "frozen must be true or false")
        rows: dict = {}
        for row in p._entries(w + ".rows", data["rows"]):
            p._keys(w + ".rows", row, ("id", "when", "looks"))
            rid = row["id"]
            p._require(rid in VARIANTS, w + ".rows", f"unknown row {rid!r}")
            p._require(rid not in rows, w + ".rows", f"row {rid} is listed twice")
            looks = p._keys(f"{w}.rows.{rid}.looks", row["looks"], VARIANTS[rid])
            p._require(set(looks.values()) <= set(ACTIONS), f"{w}.rows.{rid}.looks",
                       f"actions must be among {', '.join(ACTIONS)}")
            rows[rid] = dict(looks)
        p._require(list(rows) == list(VARIANTS), w + ".rows", "rows K1 to K14 (with K4b) must all be listed, in order")
        escalation = p._keys(w + ".escalation", data["escalation"], ESCALATION_FROM)
        p._require(set(escalation.values()) <= set(ACTIONS), w + ".escalation", "unknown action")
    except p.PolicyError as exc:
        raise LooksError(str(exc)) from exc
    return Looks(version=data["version"], rows=rows, escalation=dict(escalation), sha256=sha)


def facts_from_details(details: dict, *, orientation: str, missing: tuple = ()) -> LookFacts:
    """The facts from an analysis's `details` (S1's `causes` and `measured_at`)."""
    causes = {flag: frozenset(entry["code"] for entry in entries)
              for flag, entries in (details.get("causes") or {}).items()}
    arm = (details.get("board_arm") or {}).get("state") == "board_lost_arm_covers"
    return LookFacts(measured_at=details.get("measured_at"), orientation=orientation, missing=tuple(missing),
                     causes=causes, board_lost_under_arm=arm)


def _row_and_variant(rule_id: Optional[str], flags: c.Sufficiency, facts: LookFacts) -> tuple[str, str]:
    caused = lambda flag: facts.causes.get(flag, frozenset())  # noqa: E731
    if flags.stale:
        return "K1", "default"
    if flags.lens_unverified:
        return "K2", "default"
    if flags.blurred:
        return "K3", "default"
    if flags.occluded and "frame_edge" in caused("occluded"):
        return "K4", "frame_edge"
    if flags.occluded and "robot_body" in caused("occluded"):
        return "K4", "robot_body"
    if facts.board_lost_under_arm:  # K4b (E1, owner 2026-12-03): a lost board is not an occlusion flag
        return "K4b", "default"
    if flags.occluded:
        return "K5", "default"
    if flags.feature_not_visible:
        if "orientation_not_upright" in caused("feature_not_visible") or facts.orientation != "upright":
            return "K6", "orientation_not_upright"
        return "K6", "top_face_out_of_picture"
    if flags.depth_insufficient:
        if caused("depth_insufficient") & {"out_only", "no_outline_both_eyes"}:
            return "K7", "default"
        return "K8", "default"
    lying = facts.orientation in ("lying", "rotated")
    if rule_id == "R6" or (rule_id is None and lying):
        return "K9", ("lying_or_rotated" if lying else "unknown")
    if rule_id == "R10" or (rule_id is None and facts.missing):
        return "K10", "default"
    if rule_id in ("R3", "R11"):
        return "K11", "default"
    if rule_id == "R7":
        return "K12", ("measured_at_in" if facts.measured_at == "IN" else "measured_at_out_only")
    if rule_id == "R8":
        return "K13", "default"
    return "K14", "default"


def choose_look(looks: Looks, rule_id: Optional[str], flags: c.Sufficiency, facts: LookFacts,
                previous: Optional[Look] = None) -> Look:
    """The look for this decision. `previous` is the look already taken for this case, if any: when the same row
    fires again after a close, the look is a reframe; after a reframe, none."""
    row, variant = _row_and_variant(rule_id, flags, facts)
    action = looks.rows[row][variant]
    escalated = False
    if previous is not None and previous.row == row and previous.action in looks.escalation:
        action, escalated = looks.escalation[previous.action], True
    return Look(action=action, row=row, variant=variant, escalated=escalated)
