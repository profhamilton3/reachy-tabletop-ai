"""Part perception for a "Part presentation" capture run (#84): the observation block of #81's request.

Offline: two capture bundles in (the part run, and a run of the same procedure with the board EMPTY, which is the
reference), one `reasoner.contract.Observation` and a details record out. No detector and no design table: a part is
whatever changed on the board, and its sizes are measured, never looked up.

It reads the captures only. `ground_truth.json`, the operator's labels in the part bundle, is NEVER opened here; it
is for grading (a test alters it and expects the same answer).

Method (part_geometry, part_hole, part_colour):
  1. per zoom level and eye, the board's pose from the empty-board capture (the grid finder's; at zoom IN, when the
     finder does not find the board, zoom OUT's pose from the same head pose with the IN lens, on the simulator only:
     the robot needs its per-zoom calibration first, #28 B; details["levels"][level]["board_pose_path"]);
  2. the part's outline from the change against that capture (a cast shadow removed);
  3. a box, an upright cylinder and a lying cylinder fitted to the outlines of both eyes and both captures at zoom IN
     (OUT only if IN cannot be used, and otherwise as a cross-check);
  4. the top face rectified from the fitted solid, and tested for a round edge (a hole);
  5. sufficiency flags, and the colour over the part's pixels against the board's white.

Orientation (owner definition, #84, 2026-11-28; the contract's `Observation` states it too): a part resting on its
end face is "upright", at any turn about the vertical (that turn is yaw, not an orientation); resting on a side face
it is "lying"; "rotated" is a TILTED part, resting on no face (on an edge, or propped). This analyser reports
"rotated" only when it can tell a tilt, and it cannot yet: it fits no tilted solid (ORIENTATIONS_REPORTED). A tilted
part explains no fitted solid, so it comes out "unknown" (24 of 24 tilted sim cases, 30 and 45 degrees). Here
"upright" is a square or round footprint with its axis vertical; "lying" a non-square footprint or a horizontal
cylinder. A block whose three sizes are equal cannot be told from lying.

The height and width bounds are `floor + half the spread over where the edge is put + half the spread between the
two captures + 2 sigma of the fit`. The floors were set on the SIMULATOR's development cases (upright, clear) and
are provisional: nothing here has been measured on the robot.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from reachy_ai.camera_zoom import EYES
from reachy_ai.pair_bundle import BadBundle, read_bundle
from reachy_ai.perception import focus as focus_mod
from reachy_ai.perception import measurement_calibration as mcal
from reachy_ai.perception import part_colour, part_hole
from reachy_ai.perception import part_geometry as pg
from reachy_ai.perception import robot_body
from reachy_ai.perception.stereo_depth import StereoGeometry
from reachy_ai.reasoner import contract as c

#: v2 (2026-11-28, #84): the robust solid fit (part_geometry.fit_solid: full-precision silhouettes, a height scan
#: after the multi-start, the joint covariance); v1 was the same model with the solver stopping short along the
#: height-width trade-off.
METHOD = "silhouette-solid-fit.v2"
LEVELS = ("IN", "OUT")                 # in order of preference for measuring
NECK_JOINTS = ("neck_roll", "neck_pitch", "neck_yaw")

# A solid is accepted only if it explains the outline.
COST_LIMIT = 0.16                      # mean soft-L1 cost per outline point, px^2
IOU_LIMIT = 0.92                       # worst view's overlap with the observed outline
KIND_COST_RATIO = 2.0                  # the other kind must cost at least this much more, or the kind is unknown
KIND_COST_MARGIN = 0.02
SQUARE_TOLERANCE = 0.12                # |a - b| / max(a, b) under this is a square footprint

# The smallest 0.5 mm step at which 95 % of the 320 upright development cases (any turn) fall inside their bound
# (304 of 320 at 4.0; heights read about 2 mm short in the simulator). Provisional: nothing measured on the robot.
HEIGHT_BOUND_FLOOR_MM = 4.0
WIDTH_BOUND_FLOOR_MM = 1.5             # provisional, from the sim development set
EDGE_UNCERTAINTY_PX = 0.5
HEIGHT_BOUND_LIMIT_MM = 12.0           # a wider bound is "depth_insufficient"

NECK_TOLERANCE_DEG = 1.0               # a part capture and its reference must share the head pose
SHIFT_APPLY_PX = 0.5                   # smaller image shifts are left alone
BLUR_EDGE_PX = 2.2                     # the outline's 25-75 % width above this is blur (sharp: about 1.0-1.4)
BLUR_SHARPNESS_RATIO = 0.5             # the board's sharpness against the reference's, at the same zoom
HIDDEN_OUTLINE_LIMIT = 0.3             # more of the outline than this against dark tape: it cannot be measured
OTHER_CHANGE_SHARE = 0.3               # other changed area on the board, against the part's
CAPTURE_MOVE_LIMIT_M = 0.006           # the part's centre between the two captures
SKEW_LIMIT_MS = 500.0
TOP_FACE_VISIBLE = 0.9
#: What `choose` can say. "rotated" (a tilt) is left out until a tilted solid is fitted: a part whose tilt cannot be
#: measured is "unknown", never "rotated" by elimination.
ORIENTATIONS_REPORTED = ("upright", "lying", "unknown")


class PartRefused(ValueError):
    """The two bundles cannot be analysed at all. The message says why."""


# ---------------------------------------------------------------- the bundles

@dataclass(frozen=True)
class Shot:
    """One captured pair of a part-presentation run."""
    level: str                # the cameras' zoom read-back
    requested: str            # the step's zoom
    images: dict              # eye -> BGR
    neck_deg: dict | None
    skew_ms: float | None
    frame_stamps: tuple       # per eye, whatever says which frame it is
    lens_warning: str | None
    source: str
    sim_lens: str | None
    folder: str
    arm: object = None        # robot_body.ArmPose from the pair's arm_context, or None (never guessed)


@dataclass(frozen=True)
class Run:
    name: str
    sha256: str               # of the bundle's bytes
    capture: dict
    shots: tuple

    def at(self, level: str) -> list:
        return [s for s in self.shots if s.level == level]


def _neck(entry: dict) -> dict | None:
    neck = entry.get("neck_deg")
    if not isinstance(neck, dict) or any(n not in neck for n in NECK_JOINTS):
        return None
    return {n: float(neck[n]) for n in NECK_JOINTS}


def load_run(source, name: str | None = None) -> Run:
    """A part-presentation bundle (a path, or its bytes), checked against its manifest."""
    if isinstance(source, (bytes, bytearray)):
        data, name = bytes(source), name or "part-presentation.zip"
    else:
        path = Path(source)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise PartRefused(f"{path}: {exc}") from exc
        name = name or path.name
    try:
        _, files = read_bundle(data)
        capture = json.loads(files["capture.json"])
    except (BadBundle, KeyError, ValueError) as exc:
        raise PartRefused(f"{name}: {exc}") from exc
    if capture.get("kind") != "part":
        raise PartRefused(f"{name} is a {capture.get('kind')!r} capture, not a part presentation")
    shots = []
    for step in capture["steps"]:
        requested = step.get("requested_zoom")
        if not requested:  # the starting-zoom capture and the head-only steps are not measured
            continue
        for entry in step["captures"]:
            folder = entry["folder"]
            meta = json.loads(files[f"{folder}/pair.json"])
            context = meta.get("camera_context") or {}
            profile = context.get("analysis_profile") or {}
            zoom = context.get("zoom") or {}
            images = {}
            for eye in EYES:
                image = cv2.imdecode(np.frombuffer(files[f"{folder}/{eye}.jpg"], np.uint8), cv2.IMREAD_COLOR)
                if image is None:
                    raise PartRefused(f"{name}: {folder}/{eye}.jpg is not an image")
                images[eye] = image
            received = meta.get("frames_received") or {}
            stamps = tuple(json.dumps(received.get(eye), sort_keys=True) for eye in EYES if received.get(eye))
            shots.append(Shot(entry.get("zoom_level"), requested, images, _neck(entry),
                              entry.get("observation_skew_ms"), stamps, zoom.get("warning"),
                              capture.get("source") or profile.get("source") or "robot",
                              (capture.get("sim_lens") or profile.get("lens")), folder,
                              robot_body.arm_pose_from_meta(meta)))
    if not shots:
        raise PartRefused(f"{name} has no capture at zoom OUT or IN")
    return Run(name, hashlib.sha256(data).hexdigest(), capture, tuple(shots))


def reference_problems(reference: Run, profile_zoom: str | None = None) -> list:
    """Why `reference` cannot serve as the empty-board reference: [] when each eye's board is found at each zoom."""
    problems = []
    for level in LEVELS:
        shots = reference.at(level)
        if not shots:
            problems.append(f"no capture reads back zoom {level}")
            continue
        for eye in EYES:
            try:
                lens = pg.eye_lens(shots[0].source, level, eye, shots[0].sim_lens or "distorted", profile_zoom)
            except pg.NoCameraModel as exc:
                problems.append(str(exc))
                break
            errors = []
            for shot in shots:
                try:
                    pg.fit_board(shot.images[eye], lens, shot.source)
                    break
                except pg.BoardNotFound as exc:
                    errors.append(str(exc))
            else:
                problems.append(f"zoom {level}: {errors[-1]}")
    return problems


# ---------------------------------------------------------------- the views

#: Where a level's board pose came from (owner, 2026-11-29, #84/#80): the grid finder on that zoom's empty-board
#: capture, or, when the finder does not find the board at zoom IN, zoom OUT's fit at the same head pose carried over
#: with the IN lens (part_geometry.board_pose_at_zoom; simulator only until the per-zoom calibration, #28 B).
POSE_FINDER, POSE_DERIVED = "finder", "derived_from_out"
DERIVED_LEVEL, DERIVED_FROM = "IN", "OUT"


@dataclass
class LevelViews:
    level: str
    poses: dict = field(default_factory=dict)         # eye -> BoardPoseEye
    references: dict = field(default_factory=dict)    # eye -> the empty-board image
    per_shot: list = field(default_factory=list)      # [(Shot, {eye: View})]
    problems: list = field(default_factory=list)
    pose_paths: dict = field(default_factory=dict)    # eye -> POSE_FINDER or POSE_DERIVED
    notes: list = field(default_factory=list)         # why a pose was derived (the finder's own words)

    def views(self) -> list:
        return [view for _, eyes in self.per_shot for view in eyes.values()]

    def usable(self) -> bool:
        return bool(self.per_shot) and all(len(eyes) == 2 for _, eyes in self.per_shot)


def _same_head(a: dict | None, b: dict | None) -> bool:
    return a is not None and b is not None and max(abs(a[n] - b[n]) for n in NECK_JOINTS) <= NECK_TOLERANCE_DEG


def derived_pose(eye: str, source: str, lens: pg.EyeLens | None, empties: list, base: LevelViews):
    """(the board pose, the empty-board capture it is used with) of `eye` at `lens`'s zoom, carried over from
    `base`, the same reference's views at another zoom. NoZoomTransfer, saying why, when it cannot be: not a
    simulator capture (no per-zoom calibration, #28 B), no pose at `base`'s zoom, or no empty-board capture at this
    zoom from the same head pose as the one `base`'s pose was fitted on."""
    pg.check_zoom_transfer(source)
    if eye not in base.poses:
        raise pg.NoZoomTransfer(f"zoom {base.level} gave no board pose in the {eye} eye to derive one from")
    fitted_on = base.references[eye]
    empty = next((e for e in empties if _same_head(e.neck_deg, fitted_on.neck_deg)), None)
    if empty is None:
        raise pg.NoZoomTransfer(f"no empty-board capture at this zoom shares the head pose of the zoom {base.level} "
                                "one the board was found on")
    return pg.board_pose_at_zoom(base.poses[eye], lens, source), empty


def level_views(level: str, part: Run, reference: Run, profile_zoom: str | None = None,
                outline_offset_px: float = 0.0, poses: tuple | None = None,
                derive_from: LevelViews | None = None) -> LevelViews:
    """The part's outlines at one zoom, each eye against that eye's empty-board capture at the same zoom.

    The board pose is the grid finder's on this zoom's empty-board capture. When the finder does not find the board
    and `derive_from` (the same reference's views at another zoom) is given, the pose is derived from it
    (derived_pose); `pose_paths` records which, per eye."""
    out = LevelViews(level)
    shots, empties = part.at(level), reference.at(level)
    if not shots:
        out.problems.append(f"no part capture reads back zoom {level}")
        return out
    if not empties:
        out.problems.append(f"the empty-board reference has no capture at zoom {level}")
        return out
    first = shots[0]
    if empties[0].source != first.source:
        out.problems.append(f"the reference is a {empties[0].source} capture and the part a {first.source} one")
        return out
    if poses is not None:
        out.poses, out.references = dict(poses[0]), dict(poses[1])
    else:
        for eye in EYES:
            try:
                lens = pg.eye_lens(first.source, level, eye, first.sim_lens or "distorted", profile_zoom)
            except pg.NoCameraModel as exc:
                problem = str(exc)
                if derive_from is not None:
                    try:
                        derived_pose(eye, first.source, None, empties, derive_from)
                    except pg.NoZoomTransfer as refused:
                        problem += f"; {refused}"
                out.problems.append(problem)
                return out
            errors = []
            for empty in empties:
                try:
                    out.poses[eye] = pg.fit_board(empty.images[eye], lens, first.source)
                    out.references[eye] = empty
                    out.pose_paths[eye] = POSE_FINDER
                    break
                except pg.BoardNotFound as exc:
                    errors.append(str(exc))
            if eye not in out.poses and derive_from is not None:
                try:
                    out.poses[eye], out.references[eye] = derived_pose(eye, first.source, lens, empties, derive_from)
                    out.pose_paths[eye] = POSE_DERIVED
                    out.notes.append(f"{errors[-1]}: the {eye} eye's board pose is zoom {derive_from.level}'s, "
                                     f"carried over with the zoom {level} lens")
                except pg.NoZoomTransfer as refused:
                    errors[-1] += f"; {refused}"
            if eye not in out.poses:
                out.problems.append(errors[-1])
    for shot in shots:
        eyes = {}
        for eye, pose in out.poses.items():
            empty = out.references[eye]
            if not _same_head(shot.neck_deg, empty.neck_deg):
                out.problems.append(f"{shot.folder}: the neck differs from the reference's (or was not read) by more "
                                    f"than {NECK_TOLERANCE_DEG} deg")
                continue
            current = shot.images[eye]
            base = empty.images[eye]
            if base.shape != current.shape:
                out.problems.append(f"{shot.folder}: the {eye} image size differs from the reference's")
                continue
            dx, dy = pg.head_shift(base, current)
            if math.hypot(dx, dy) > SHIFT_APPLY_PX:
                base = cv2.warpAffine(base, np.float32([[1, 0, dx], [0, 1, dy]]),
                                      (base.shape[1], base.shape[0]), borderMode=cv2.BORDER_REPLICATE)
            silhouette = pg.find_silhouette(base, current, pose.board_mask(current.shape, 0.02),
                                            outline_offset_px=outline_offset_px)
            if silhouette is None:
                out.problems.append(f"{shot.folder}: no part found on the board in the {eye} eye")
                continue
            eyes[eye] = pg.View(pose, silhouette)
        if eyes:
            out.per_shot.append((shot, eyes))
    return out


# ---------------------------------------------------------------- which solid

def kind_of(model: str) -> str:
    return "block" if model == "box" else "cylinder"


def choose(fits: dict) -> tuple:
    """(the chosen fit or None, kind, orientation, why). The orientation is one of ORIENTATIONS_REPORTED."""
    ranked = sorted(fits.values(), key=lambda f: f.cost)
    best = ranked[0]
    if best.cost > COST_LIMIT or best.iou < IOU_LIMIT:
        return None, "unknown", "unknown", (f"no solid explains the outline (best: {best.model}, cost "
                                            f"{best.cost:.3f}, limit {COST_LIMIT}; overlap {best.iou:.2f}, limit "
                                            f"{IOU_LIMIT})")
    kind = kind_of(best.model)
    others = [f for f in ranked[1:] if kind_of(f.model) != kind]
    if others and others[0].cost < KIND_COST_RATIO * best.cost + KIND_COST_MARGIN:
        return None, "unknown", "unknown", (f"a {kind_of(others[0].model)} fits almost as well as a {kind} "
                                            f"(cost {others[0].cost:.3f} against {best.cost:.3f})")
    if best.model == "cylinder":
        return best, kind, "upright", "an upright cylinder"
    if best.model == "lying_cylinder":
        return best, kind, "lying", "a cylinder with its axis horizontal"
    longer, shorter = best.footprint_m
    if (longer - shorter) / longer < SQUARE_TOLERANCE:
        return best, kind, "upright", "a square footprint"
    return best, kind, "lying", f"a {longer * 1000:.0f} x {shorter * 1000:.0f} mm footprint: a side face is down"


def width_m(fit) -> float:
    longer, shorter = fit.footprint_m
    if fit.model == "box" and (longer - shorter) / longer < SQUARE_TOLERANCE:
        return (longer + shorter) / 2
    return shorter


def _bounds(fit, part: Run, reference: Run, views: LevelViews) -> dict:
    """The height and width bounds (mm) and their parts."""
    poses = (views.poses, views.references)
    edge = []
    for offset in (-EDGE_UNCERTAINTY_PX, EDGE_UNCERTAINTY_PX):
        moved = level_views(views.level, part, reference, outline_offset_px=offset, poses=poses)
        edge.append(pg.fit_solid(fit.model, moved.views(), start=fit.params))
    per_capture = [pg.fit_solid(fit.model, list(eyes.values()), start=fit.params) for _, eyes in views.per_shot]

    def spread(fits, measure):
        values = [measure(f) for f in fits]
        return (max(values) - min(values)) / 2 * 1000 if len(values) > 1 else 0.0

    coupling = height_width_coupling(fit)
    heights = {"floor": HEIGHT_BOUND_FLOOR_MM, "edge": spread(edge, lambda f: f.height_m),
               "captures": spread(per_capture, lambda f: f.height_m), "fit_2sigma": coupling.pop("height_2sigma_mm")}
    widths = {"floor": WIDTH_BOUND_FLOOR_MM, "edge": spread(edge, width_m),
              "captures": spread(per_capture, width_m), "fit_2sigma": coupling.pop("width_2sigma_mm")}
    centres = np.array([[f.params["x"], f.params["y"]] for f in per_capture])
    moved_m = float(np.linalg.norm(centres - centres.mean(axis=0), axis=1).max() * 2) if len(centres) > 1 else 0.0
    return {"height_mm": round(sum(heights.values()), 2), "width_mm": round(sum(widths.values()), 2),
            "height_parts_mm": {k: round(v, 2) for k, v in heights.items()},
            "width_parts_mm": {k: round(v, 2) for k, v in widths.items()}, "moved_between_captures_m": moved_m,
            "height_width": coupling}


def _gradient(fit, measure) -> np.ndarray:
    """d measure / d parameter, in pg.MODELS order, of a SolidFit's derived size (central differences)."""
    out = []
    for name in pg.MODELS[fit.model]:
        e = 1e-7
        up = dataclasses.replace(fit, params={**fit.params, name: fit.params[name] + e})
        down = dataclasses.replace(fit, params={**fit.params, name: fit.params[name] - e})
        out.append((measure(up) - measure(down)) / (2 * e))
    return np.array(out)


def height_width_coupling(fit) -> dict:
    """The fit's 2-sigma terms for the height and the width, from the parameters' JOINT covariance, and how the two
    are tied: from above, a wider, shorter solid explains nearly the same outline (#84), so their errors are not
    independent. The contract's Observation has one bound per size and no joint field, so the tie travels here
    (details["bounds"]["height_width"], and the part-scene annex): `correlation`, `width_per_height_mm` (how far
    the width moves per mm of height along the trade-off) and `width_2sigma_given_height_mm` (the width's fit term
    if the height were known). The width's own fit term is the full (marginal) one, so it already includes the share
    that comes from the height's uncertainty."""
    g_h, g_w = _gradient(fit, lambda f: f.height_m), _gradient(fit, width_m)
    covariance = fit.covariance if fit.covariance is not None else np.diag(
        [fit.sigma[n] ** 2 for n in pg.MODELS[fit.model]])
    var_h, var_w, cov = float(g_h @ covariance @ g_h), float(g_w @ covariance @ g_w), float(g_h @ covariance @ g_w)
    rho = cov / math.sqrt(var_h * var_w) if var_h > 0 and var_w > 0 else 0.0
    rho = max(-1.0, min(1.0, rho))
    return {"height_2sigma_mm": 2000 * math.sqrt(max(var_h, 0.0)), "width_2sigma_mm": 2000 * math.sqrt(max(var_w, 0.0)),
            "correlation": round(rho, 3), "width_per_height_mm": round(cov / var_h, 3) if var_h > 0 else 0.0,
            "width_2sigma_given_height_mm": round(2000 * math.sqrt(max(var_w, 0.0) * (1 - rho ** 2)), 3)}


def top_face(fit) -> part_hole.TopFace:
    p = fit.params
    if fit.model == "cylinder":
        return part_hole.TopFace(p["x"], p["y"], p["h"], 0.0, p["d"] / 2, p["d"] / 2, True)
    return part_hole.TopFace(p["x"], p["y"], p["h"], p["yaw"], p["a"] / 2, p["b"] / 2, False)


def top_face_visible(face: part_hole.TopFace, views: LevelViews) -> float:
    """The share of the top face's outline inside the frame, in the better eye."""
    if face.round:
        angles = np.linspace(0, 2 * math.pi, 72, endpoint=False)
        local = face.half_a * np.column_stack([np.cos(angles), np.sin(angles)])
    else:
        t = np.linspace(-1, 1, 19)
        local = np.vstack([np.column_stack([t * face.half_a, np.full(19, s * face.half_b)]) for s in (-1, 1)]
                          + [np.column_stack([np.full(19, s * face.half_a), t * face.half_b]) for s in (-1, 1)])
    shares = []
    for _, eyes in views.per_shot:
        for view in eyes.values():
            pixels = view.pose.project(face.board_points(local))
            height, width = view.silhouette.mask.shape
            shares.append(float(((pixels[:, 0] >= 0) & (pixels[:, 0] < width - 1)
                                 & (pixels[:, 1] >= 0) & (pixels[:, 1] < height - 1)).mean()))
    return max(shares, default=0.0)


# ---------------------------------------------------------------- sufficiency

def board_sharpness_ratio(views: LevelViews) -> float | None:
    """The sharpness of the board's squares (away from the part) against the empty reference's, at the same zoom:
    the lowest ratio over the eyes and captures."""
    ratios = []
    for shot, eyes in views.per_shot:
        for eye, view in eyes.items():
            quads = [view.pose.cell_quad(r, col) for r in (2, 3) for col in (1, 2, 3)]
            mask = np.zeros(view.silhouette.mask.shape, np.uint8)
            for quad in quads:
                cv2.fillPoly(mask, [np.round(quad).astype(np.int32)], 1)
            mask = cv2.dilate(mask, np.ones((9, 9), np.uint8))  # the tape's edges are what carries sharpness
            near_part = cv2.dilate(view.silhouette.mask.astype(np.uint8), np.ones((31, 31), np.uint8))
            mask[near_part > 0] = 0
            if mask.sum() < 500:
                continue
            now = focus_mod.sharpness(shot.images[eye], mask)["laplacian_var"]
            before = focus_mod.sharpness(views.references[eye].images[eye], mask)["laplacian_var"]
            if before > 1.0:
                ratios.append(now / before)
    return min(ratios) if ratios else None


def stale_reasons(shots: list) -> list:
    reasons = []
    for shot in shots:
        if shot.skew_ms is not None and shot.skew_ms > SKEW_LIMIT_MS:
            reasons.append(f"{shot.folder}: the two eyes' frames are {shot.skew_ms:.0f} ms apart")
    stamps = [s.frame_stamps for s in shots if s.frame_stamps]
    if len(stamps) > 1 and len(set(stamps)) < len(stamps):
        reasons.append("two captures carry the same received frames: no new frame arrived between them")
    return reasons


def lens_reasons(shots: list) -> list:
    reasons = [f"{s.folder}: the cameras read back zoom {s.level}, not {s.requested}"
               for s in shots if s.level != s.requested]
    reasons += [f"{s.folder}: {s.lens_warning}" for s in shots if s.lens_warning]
    return reasons


# ---------------------------------------------------------------- colour

def colour_samples(views: LevelViews, face: part_hole.TopFace | None, hole: part_hole.HoleReading | None) -> list:
    samples = []
    for shot, eyes in views.per_shot:
        for eye, view in eyes.items():
            image = shot.images[eye]
            mask = cv2.erode(view.silhouette.mask.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
            mask &= view.silhouette.difference > pg.DIFF_THRESHOLD  # not the board seen through a bore
            if face is not None and hole is not None and hole.state == "present":
                angles = np.linspace(0, 2 * math.pi, 48, endpoint=False)
                radius = hole.diameter_mm / 2000 + 0.0015
                centre = np.array(hole.offset_mm) / 1000
                ring = view.pose.project(face.board_points(
                    centre + radius * np.column_stack([np.cos(angles), np.sin(angles)])))
                opening = np.zeros(mask.shape, np.uint8)
                cv2.fillPoly(opening, [np.round(ring).astype(np.int32)], 1)
                mask &= ~opening.astype(bool)
            white = np.zeros(mask.shape, np.uint8)
            for row in (1, 2, 3):
                for column in (1, 2, 3):
                    cv2.fillPoly(white, [np.round(view.pose.cell_quad(row, column)).astype(np.int32)], 1)
            near_part = cv2.dilate(view.silhouette.mask.astype(np.uint8), np.ones((25, 25), np.uint8))
            samples.append((image, mask, white.astype(bool) & ~near_part.astype(bool)))
    return samples


# ---------------------------------------------------------------- the analysis

@dataclass(frozen=True)
class PartResult:
    observation: c.Observation
    details: dict

    def to_dict(self) -> dict:
        return {"observation": self.observation.to_dict(), "details": self.details}


def _fit_record(fit) -> dict:
    return {"model": fit.model, "cost": round(fit.cost, 4), "rms_px": round(fit.rms_px, 3),
            "overlap": round(fit.iou, 3),
            "params": {k: round(math.degrees(v) if k == "yaw" else v * 1000, 2) for k, v in fit.params.items()}}


def robot_body_state(primary) -> dict:
    """Is the robot's own arm in the picture against the part? (S1b) Read from the arm joint angles recorded with
    the measured captures and each eye's board pose; "unknown" when nothing was measured or no joints were recorded."""
    if primary is None:
        return {"state": "unknown", "reason": "no part outline was measured"}
    pose = next((shot.arm for shot, _ in primary.per_shot if shot.arm is not None), None)
    poses, masks = {}, {}
    for _, eyes in primary.per_shot:
        for eye, view in eyes.items():
            mask = view.silhouette.mask.astype(bool)
            masks[eye] = mask if eye not in masks else masks[eye] | mask
            poses[eye] = view.pose
    return robot_body.assess(pose, poses, masks)


def board_arm_state(levels: dict, part: Run) -> dict:
    """K4b: the board's pose in each eye at any zoom (OUT first), and, for an eye that has none, whether the projected
    arm covers the board's region there (robot_body.board_arm). Sim captures only: the rig that carries the other eye's
    pose over is the sim's (a robot capture has no per-zoom calibration yet, #28 B), so a robot capture with a lost
    eye says "unknown"."""
    first = part.shots[0]
    poses = {eye: next((views.poses[eye] for views in levels.values() if eye in views.poses), None) for eye in EYES}
    lenses = {}
    if first.source == "sim":
        level = next((lv for lv, views in levels.items() if views.poses), DERIVED_FROM)
        lenses = {eye: pg.eye_lens("sim", level, eye, first.sim_lens or "distorted") for eye in EYES}
    rig = None
    if first.source == "sim":
        geometry = StereoGeometry("sim", first.sim_lens or "distorted")
        rig = (geometry.R, geometry.T)
    arm = next((shot.arm for shot in part.shots if shot.arm is not None), None)
    shape = first.images[EYES[0]].shape[:2]
    return robot_body.board_arm(arm, poses, lenses, shape, rig)


def analyse(part, reference, *, bundle_path: str | None = None, profile_zoom: str | None = None,
            measurement_calibration: bool = True, calibration_file=None) -> PartResult:
    """The observation of one part presentation. `part` and `reference` are bundle paths, bytes or `Run`s;
    `reference` is a run of the same procedure with the board empty. `profile_zoom` is the zoom level the robot's
    lens calibration is valid at (unused for the simulator).

    `measurement_calibration` (default on) subtracts the sim bias file's per-measurement bias from the height, the
    width and a present hole's diameter of a SIM capture, before the observation is built (perception/
    measurement_calibration.py); a robot capture is never corrected. `calibration_file` names another file (tests).
    The record is `details["measurement_calibration"]`."""
    part = part if isinstance(part, Run) else load_run(part)
    reference = reference if isinstance(reference, Run) else load_run(reference)
    reasons = {name: [] for name in c.SUFFICIENCY_FLAGS}
    causes = {name: [] for name in c.SUFFICIENCY_FLAGS}

    def raise_flag(flag: str, code: str, text: str, **data) -> None:
        """One reason for `flag`: its sentence, and the cause as data (details["causes"], #128; not the contract)."""
        reasons[flag].append(text)
        causes[flag].append({"code": code, "text": text, **data})

    details: dict = {"method": METHOD, "part_bundle": {"name": part.name, "sha256": part.sha256},
                     "reference_bundle": {"name": reference.name, "sha256": reference.sha256},
                     "source": part.shots[0].source, "levels": {}, "measured_at": None,
                     "edge_contact": None}

    base = level_views(DERIVED_FROM, part, reference, profile_zoom)
    levels = {level: base if level == DERIVED_FROM else
              level_views(level, part, reference, profile_zoom,
                          derive_from=base if level == DERIVED_LEVEL else None) for level in LEVELS}
    for level, views in levels.items():
        details["levels"][level] = {
            "problems": list(views.problems), "captures": len(views.per_shot),
            "board_rms_px": {eye: round(p.rms_px, 3) for eye, p in views.poses.items()},
            "board_pose_path": dict(views.pose_paths)}
        if views.notes:
            details["levels"][level]["board_pose_notes"] = list(views.notes)
    primary = next((levels[level] for level in LEVELS if levels[level].usable()), None)

    fit, kind, orientation, why = None, "unknown", "unknown", "no zoom level gave an outline in both eyes"
    bounds, hole, face, colour = None, None, None, None
    if primary is None:
        problems = [p for views in levels.values() for p in views.problems]
        raise_flag("depth_insufficient", "no_outline_both_eyes", why + ": " + "; ".join(problems),
                   problems=problems)
    else:
        details["measured_at"] = primary.level
        fits = pg.fit_all(primary.views())
        details["levels"][primary.level]["fits"] = [_fit_record(f) for f in sorted(fits.values(),
                                                                                     key=lambda f: f.cost)]
        fit, kind, orientation, why = choose(fits)
        if fit is not None:
            bounds = _bounds(fit, part, reference, primary)
            details["bounds"] = bounds
            longer, shorter = fit.footprint_m
            # where the solid stands, in the board frame (origin r2c2's centre, +x far row, +y column 1): for the
            # perceived-scene adapter (#101)
            details["solid"] = {"model": fit.model, "x_mm": round(fit.params["x"] * 1000, 2),
                                "y_mm": round(fit.params["y"] * 1000, 2),
                                "sigma_x_mm": round(fit.sigma["x"] * 1000, 3),
                                "sigma_y_mm": round(fit.sigma["y"] * 1000, 3),
                                "footprint_mm": [round(longer * 1000, 2), round(shorter * 1000, 2)],
                                "height_mm": round(fit.height_m * 1000, 2)}
            if bounds["height_mm"] > HEIGHT_BOUND_LIMIT_MM:
                raise_flag("depth_insufficient", "height_bound",
                           f"the height bound {bounds['height_mm']:.1f} mm is over {HEIGHT_BOUND_LIMIT_MM:.0f} mm",
                           bound_mm=float(bounds["height_mm"]), limit_mm=float(HEIGHT_BOUND_LIMIT_MM))
            if bounds["moved_between_captures_m"] > CAPTURE_MOVE_LIMIT_M:
                raise_flag("occluded", "part_moved", "the fitted part moved between the two captures",
                           moved_mm=float(bounds["moved_between_captures_m"]) * 1000.0)
            other = next((levels[level] for level in LEVELS if level != primary.level and levels[level].usable()),
                         None)
            if other is not None:  # a cross-check only: never averaged in
                check = pg.fit_solid(fit.model, other.views())
                details["cross_check"] = {"level": other.level, **_fit_record(check)}
        else:
            raise_flag("occluded", "no_solid_fits", why, detail=why)
        if primary.level != "IN":
            raise_flag("depth_insufficient", "out_only",
                       "measured at zoom OUT only (IN not usable: " + "; ".join(levels["IN"].problems) + ")",
                       detail="; ".join(levels["IN"].problems))

        worst_other = max((v.silhouette.other_area_px / max(v.silhouette.area_px, 1) for v in primary.views()),
                          default=0.0)
        if worst_other > OTHER_CHANGE_SHARE:
            raise_flag("occluded", "another_object",
                       f"something else on the board changed too ({worst_other:.0%} of the part's area)",
                       share=float(worst_other))
        hidden = max((v.silhouette.hidden_share for v in primary.views()), default=0.0)
        details["outline_hidden_share"] = round(hidden, 3)
        if hidden > HIDDEN_OUTLINE_LIMIT:
            raise_flag("depth_insufficient", "dark_tape",
                       f"{hidden:.0%} of the outline runs into dark tape: move the part to the marked spot",
                       hidden_share=float(hidden))
        details["edge_contact"] = any(v.silhouette.touches_frame for v in primary.views())
        if details["edge_contact"]:
            raise_flag("occluded", "frame_edge", "the part is cut off by the edge of the picture")

        widths = [v.silhouette.edge_width_px for v in primary.views() if math.isfinite(v.silhouette.edge_width_px)]
        edge_width = float(np.median(widths)) if widths else None
        ratio = board_sharpness_ratio(primary)
        details["sharpness"] = {"outline_edge_width_px": None if edge_width is None else round(edge_width, 2),
                                "board_ratio_to_reference": None if ratio is None else round(ratio, 3)}
        if edge_width is not None and edge_width > BLUR_EDGE_PX:
            raise_flag("blurred", "outline_wide", f"the part's outline is {edge_width:.1f} px wide (limit "
                       f"{BLUR_EDGE_PX})", edge_width_px=float(edge_width))
        if ratio is not None and ratio < BLUR_SHARPNESS_RATIO:
            raise_flag("blurred", "board_soft", f"the board is {ratio:.2f} as sharp as in the reference "
                       f"(limit {BLUR_SHARPNESS_RATIO})", ratio=float(ratio))

        if fit is not None and orientation == "upright":
            face = top_face(fit)
            visible = top_face_visible(face, primary)
            details["top_face_in_frame"] = round(visible, 3)
            if visible < TOP_FACE_VISIBLE:
                raise_flag("feature_not_visible", "top_face_out_of_picture",
                           f"only {visible:.0%} of the top face is in the picture", visible=float(visible))
            if primary.level != "IN":
                raise_flag("feature_not_visible", "needs_zoom_in", "the top face needs zoom IN")
            elif reasons["blurred"]:
                hole = part_hole.HoleReading("unknown", None, None, 0.0, None, 0, "the picture is blurred")
            else:
                hole = part_hole.read_hole([(shot.images[eye], view.pose) for shot, eyes in primary.per_shot
                                            for eye, view in eyes.items()], face)
        colour = part_colour.observed_colour(colour_samples(primary, face, hole))

    if orientation != "upright":
        raise_flag("feature_not_visible", "orientation_not_upright",
                   f"orientation is {orientation}: the face a hole would be in is not known to be on top",
                   orientation=orientation)
    details["board_arm"] = board_arm_state(levels, part)
    robot = robot_body_state(primary)
    details["robot_body"] = robot
    if robot["state"] == "robot_body":
        overlap = {eye: entry["overlap_px"] for eye, entry in robot["eyes"].items()}
        text = "the robot's own arm is in the picture against the part (" + ", ".join(
            f"{eye} eye {n} px" for eye, n in overlap.items()) + ")"
        if reasons["occluded"]:
            raise_flag("occluded", "robot_body", text, overlap_px=overlap)
        if any(entry["code"] == "top_face_out_of_picture" for entry in causes["feature_not_visible"]):
            raise_flag("feature_not_visible", "robot_body", text, overlap_px=overlap)
    used = list(part.shots)  # every measured capture, whatever zoom it read back
    for text in stale_reasons(used):
        raise_flag("stale", "stale_frames", text)
    for text in lens_reasons(used):
        raise_flag("lens_unverified", "lens_not_read_back", text)

    if hole is None:
        hole = part_hole.HoleReading("unknown", None, None, 0.0, None, 0, "the top face was not examined")
    height_mm = None if fit is None else round(fit.height_m * 1000, 2)
    width_mm = None if fit is None else round(width_m(fit) * 1000, 2)
    hole_mm = hole.diameter_mm if hole.state == "present" else None
    calibration, record = mcal.resolve(details["source"], enabled=measurement_calibration, path=calibration_file,
                                     method=METHOD)
    hole_record = hole.to_dict()
    if calibration is not None:
        if fit is None or orientation != "upright":
            record = mcal.not_applied(
                "nothing corrected: the bias was fitted on upright parts (any turn) and this capture has no upright "
                "measurement", details["source"])
        else:
            bias = calibration.bias_mm
            record["uncorrected"] = {"height_mm": height_mm, "width_mm": width_mm,
                                     "hole_diameter_mm": hole_mm}
            record["corrections"] = {"height_mm": bias["height_mm"], "width_mm": bias["width_mm"]}
            height_mm = round(height_mm - bias["height_mm"], 2)
            width_mm = round(width_mm - bias["width_mm"], 2)
            # the part-scene adapter reads the solid's size: corrected the same way
            solid = details["solid"]
            solid["height_mm"] = round(solid["height_mm"] - bias["height_mm"], 2)
            solid["footprint_mm"] = [round(v - bias["width_mm"], 2) for v in solid["footprint_mm"]]
            if hole_mm is not None:
                record["corrections"]["hole_diameter_mm"] = bias["hole_diameter_mm"]
                hole_mm = round(hole_mm - bias["hole_diameter_mm"], 2)
                hole_record["diameter_mm"] = hole_mm
    details["measurement_calibration"] = record
    details.update(shape_reason=why, hole=hole_record, colour=None if colour is None else colour.to_dict(),
                   flag_reasons={k: v for k, v in reasons.items() if v},
                   causes={k: v for k, v in causes.items() if v})

    observation = c.Observation(
        kind=kind,
        height_mm=None if fit is None else c.Measurement(height_mm, bounds["height_mm"]),
        width_mm=None if fit is None else c.Measurement(width_mm, bounds["width_mm"]),
        hole=c.Hole(hole.state, c.Measurement(hole_mm, hole.bound_mm) if hole.state == "present" else None),
        orientation=orientation,
        sufficiency=c.Sufficiency(**{name: bool(reasons[name]) for name in c.SUFFICIENCY_FLAGS}),
        bundle=c.Bundle(bundle_path or part.name, part.sha256),
        colour=None if colour is None else c.Colour(colour.name, colour.lab_median, colour.confidence,
                                                    colour.reliable))
    return PartResult(observation, details)
