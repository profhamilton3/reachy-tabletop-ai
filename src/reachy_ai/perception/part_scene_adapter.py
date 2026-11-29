"""Part presentation captures to a perceived_scene.v1 document (#101), for SceneMemoryStore (#85) and the scene-based
paths of the reasoner (#80).

In: one Part presentation run (#84), the session's empty-board reference run, and the session's head-sweep board
pose (`scene_builder.HeadSweepFit`), with the rig the sweep was taken under. Out: a `PartScene`:
  - `scene`, a `perceived_scene.v1` document that `scene_contract` validates: one PerceivedObject per presented part
    (kind, centre and measured size in the torso frame, provisional bounds, the cell it stands on, provenance with the
    part bundle's SHA-256, the RigIdentity), the nine cells and the board pose;
  - `parts`, one record per presented part with what perceived_scene.v1 has no field for: the whole #81 observation
    (height and width with bounds, hole, orientation, sufficiency flags, colour), the position on the board and both
    bundles' SHA-256. It travels beside the scene, keyed by scene_id and object index (`annex()`, `part_scene.v1`).
    The wire contract is not changed here: the simulator vendors it, and its parser refuses unknown fields.

SIM ONLY, like the head sweep's torso frame and SceneMemoryStore. A robot capture is refused.

REFUSALS (PartSceneRefused): no board pose; the head sweep and the part run of different sources or physical rigs;
the head sweep and the part run of DIFFERENT RIG EPOCHS (the rig moved in between, so the sweep's board pose does
not describe the part's board); an analysis of another bundle; no capture time.

How the numbers map (no detector, no stereo matching):
  - kind: block -> "cube", cylinder -> "cylinder". An "unknown" kind makes no object: every cell is then "unknown".
  - kind_confidence: 1 - (the chosen solid's fit cost / the best fit of the other kind), in [0, 1]. Not a detector
    score.
  - centre_m: the fitted solid's centre (its board-frame x, y and half its height), through the board pose into the
    torso frame. surface_point_m: the centre of its top face, the surface the cameras see.
  - size_m: measured: (footprint longer, footprint shorter, height) of the fitted solid. For a sim part these are the
    CALIBRATED sizes (analyse() corrects details["solid"] with the same biases as the observation's height and width),
    so the scene and the observation agree; the annex's `measurement_calibration` says what was done.
  - bounds_m: PROVISIONAL (perceived-scene section 1.6: no bounds row exists for this pipeline, so they may only
    refuse, never permit). Per torso axis: the board pose's own bound plus the part's in-board half-widths turned
    into torso axes; in the board frame those are the width bound across (the outline's edge bounds the centre as it
    bounds the width) and half the height bound up.
  - cell: the square whose footprint holds the centre plus that reach, else none, and every square it could touch
    is "unknown". The other squares are "empty" only when the analysis saw nothing else change against the
    empty-board reference (no `occluded` flag); otherwise "unknown".
  - stereo_samples, stereo_coverage, depth_iqr_m: 0 (no stereo matching).
  - PipelineIdentity: detector_model_sha256 is the SHA-256 of the method id (there is no detector model),
    depth_method the method id, no surface correction, bounds_model_id "none".
Nothing here commands anything; memory built from it is never a motion input.
"""
from __future__ import annotations

import hashlib
import json
import math
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
from scipy.spatial.transform import Rotation

from reachy_ai.pair_bundle import BadBundle, read_bundle
from reachy_ai.perception import part_perception as pp
from reachy_ai.perception import scene_builder as builder
from reachy_ai.perception import scene_contract as sc
from reachy_ai.reasoner import contract as c

ANNEX_SCHEMA_VERSION = "part_scene.v1"
#: the sim scene the part fixtures and the viewer's rig are modelled by (scene_builder.SIZE_TABLE has its sizes)
DEFAULT_RIG_LAYOUT_ID = "FWDCenterLabSivaPool"
METHOD_SHA256 = hashlib.sha256(pp.METHOD.encode("ascii")).hexdigest()
KINDS = {"block": "cube", "cylinder": "cylinder"}
LABELS = ("cube", "cylinder")
NOTE = ("part presentation (#84): one part, measured by fitting solids to its outline against the empty-board "
        "reference; no detector and no stereo matching. Its bounds are provisional (may only refuse). Hole, "
        "orientation, colour and the size bounds are in the part_scene.v1 annex.")


class PartSceneRefused(ValueError):
    """The inputs cannot make a valid part scene. The message says why."""


@dataclass(frozen=True)
class PartRecord:
    """What perceived_scene.v1 has no field for, for one presented part."""
    object_index: int | None               # into scene.objects; None when the part made no object
    observation: c.Observation             # the #81 observation block, as the analyser wrote it
    board_position_mm: tuple[float, float] | None  # the fitted solid's x, y in the board frame
    measured_at: str | None                # the zoom level the sizes come from
    part_bundle_sha256: str
    reference_bundle_sha256: str
    #: details["measurement_calibration"] of the analysis: whether the sim bias was applied, the file, its SHA-256 and
    #: the corrections (the Observation has no field for it)
    measurement_calibration: dict | None = None
    #: details["bounds"]["height_width"]: how the height and width bounds are tied (the robust fit, #84); the
    #: Observation has one bound per size and no field for it
    height_width: dict | None = None

    def to_dict(self) -> dict:
        return {"object_index": self.object_index, "observation": self.observation.to_dict(),
                "board_position_mm": None if self.board_position_mm is None else list(self.board_position_mm),
                "measured_at": self.measured_at, "part_bundle_sha256": self.part_bundle_sha256,
                "reference_bundle_sha256": self.reference_bundle_sha256,
                "measurement_calibration": self.measurement_calibration, "height_width": self.height_width}


@dataclass(frozen=True)
class PartScene:
    scene: sc.PerceivedScene
    parts: tuple[PartRecord, ...]
    board_sources: tuple[tuple[str, str], ...]   # SceneMemoryStore.add_scene(board_sources=...)
    board_yaw_bound_deg: float | None             # SceneMemoryStore.add_scene(board_yaw_bound_deg=...)

    def annex(self) -> dict:
        return {"schema_version": ANNEX_SCHEMA_VERSION, "scene_id": self.scene.scene_id,
                "parts": [p.to_dict() for p in self.parts]}

    def dumps_annex(self) -> str:
        return json.dumps(self.annex(), sort_keys=True, indent=2, allow_nan=False) + "\n"


# ---------------------------------------------------------------- the inputs

def _capture_files(data: bytes, name: str) -> tuple[dict, dict]:
    try:
        _, files = read_bundle(data)
        return json.loads(files["capture.json"]), files
    except (BadBundle, KeyError, ValueError) as exc:
        raise PartSceneRefused(f"{name}: {exc}") from exc


def _source_pair(files: dict, capture: dict, level: str, part_sha256: str,
                 captured_utc: str | None) -> sc.SourcePair:
    """The first capture at the measured zoom: its pair id, image hashes, receive time and neck read-back."""
    for step in capture["steps"]:
        if not step.get("requested_zoom"):
            continue
        for entry in step["captures"]:
            if entry.get("zoom_level") != level:
                continue
            meta = json.loads(files[f"{entry['folder']}/pair.json"])
            neck = entry.get("neck_deg") or {}
            if any(not isinstance(neck.get(n), (int, float)) for n in pp.NECK_JOINTS):
                raise PartSceneRefused(f"{entry['folder']}: no neck read-back")
            received = ((meta.get("frames_received") or {}).get("left") or {}).get("received_utc")
            when = received or captured_utc
            if not when:
                raise PartSceneRefused("the capture records no receive time: pass captured_utc")
            return sc.SourcePair(
                str(meta.get("pair_id") or entry.get("pair_id") or entry["folder"]), part_sha256,
                hashlib.sha256(files[f"{entry['folder']}/left.jpg"]).hexdigest(),
                hashlib.sha256(files[f"{entry['folder']}/right.jpg"]).hexdigest(),
                when, tuple(float(neck[n]) for n in pp.NECK_JOINTS))
    raise PartSceneRefused(f"no capture of the part run reads back zoom {level}")


def part_rig(capture: dict, level: str, sweep_rig: sc.RigIdentity, rig_epoch: int) -> sc.RigIdentity:
    """The part run's rig: the head sweep's physical rig and scene, at the part's zoom, calibration and epoch.

    Refused when the sweep and the part are of different sources or rig epochs: a board pose from before the rig
    moved does not describe the board the part stood on."""
    source = capture.get("source")
    if source != "sim":
        raise PartSceneRefused(f"a {source!r} part run: part scenes are sim only (the robot head sweep has no torso "
                               "frame yet, and scene memory is sim only)")
    if sweep_rig.source != source:
        raise PartSceneRefused(f"the head sweep is a {sweep_rig.source} rig but the part run is a {source} capture")
    if rig_epoch != sweep_rig.rig_epoch:
        raise PartSceneRefused(f"the part run is of rig epoch {rig_epoch} but the head sweep is of epoch "
                               f"{sweep_rig.rig_epoch}: the rig moved in between, so the sweep's board pose does not "
                               "describe this board. Take a new head sweep.")
    calibration = capture.get("calibration_id")
    if not isinstance(calibration, str) or not calibration:
        raise PartSceneRefused("the part run records no calibration_id")
    try:
        return replace(sweep_rig, zoom_level=level, calibration_id=calibration, intrinsics_sha256=calibration,
                       rig_epoch=rig_epoch)
    except sc.SceneContractError as exc:
        raise PartSceneRefused(str(exc)) from exc


def sweep_rig(data, *, rig_layout_id: str = DEFAULT_RIG_LAYOUT_ID, mount_id: str = builder.DEFAULT_MOUNT_ID,
              rig_epoch: int = 0, scene_name: str | None = None, scene_sha256: str | None = None,
              scene_revision: str | None = None) -> sc.RigIdentity:
    """The rig a head-sweep bundle (bytes) was taken under. A bundle records its source and calibration id but not
    the measured scene, the mount or the rig epoch: the caller says. Its zoom is the first read-back in the bundle
    (the part's own zoom replaces it in `part_rig`)."""
    capture, _ = _capture_files(data, "head sweep")
    if capture.get("kind") != "head":
        raise PartSceneRefused(f"the bundle is a {capture.get('kind')!r} capture, not a head sweep")
    if capture.get("source") != "sim":
        raise PartSceneRefused(f"a {capture.get('source')!r} head sweep: part scenes are sim only")
    calibration = capture.get("calibration_id")
    if not isinstance(calibration, str) or not calibration:
        raise PartSceneRefused("the head sweep records no calibration_id")
    zoom = next((e["zoom_level"] for s in capture.get("steps", []) for e in s.get("captures", [])
                 if e.get("zoom_level") in sc.ZOOM_LEVELS), "OUT")
    try:
        return sc.RigIdentity(sc.IDENTITY_VERSION, "sim", rig_layout_id, mount_id, calibration, zoom, calibration,
                              rig_epoch, scene_name, scene_sha256, scene_revision)
    except sc.SceneContractError as exc:
        raise PartSceneRefused(str(exc)) from exc


# ---------------------------------------------------------------- the scene

def _kind_confidence(details: dict, level: str, kind: str) -> float:
    fits = (details.get("levels") or {}).get(level, {}).get("fits") or []
    own = [f["cost"] for f in fits if pp.kind_of(f["model"]) == kind]
    other = [f["cost"] for f in fits if pp.kind_of(f["model"]) != kind]
    if not own or not other or min(other) <= 0:
        return 0.0
    return float(min(max(1.0 - min(own) / min(other), 0.0), 1.0))


def _size_m(solid: dict) -> tuple[float, float, float]:
    """(footprint longer, footprint shorter, height), metres. A lying cylinder: (length, diameter, diameter)."""
    longer, shorter = solid["footprint_mm"]
    return (longer / 1000, shorter / 1000, solid["height_mm"] / 1000)


def build_part_scene(part, reference, sweep: builder.HeadSweepFit, sweep_rig: sc.RigIdentity, *, rig_epoch: int,
                     result: pp.PartResult | None = None, captured_utc: str | None = None,
                     scene_id: str | None = None, created_utc: str | None = None,
                     code: tuple[str, bool] | None = None) -> PartScene:
    """One PartScene from one part run. `part` and `reference` are bundle bytes or paths; `result` an analysis of
    exactly that part run (made here when not given). `rig_epoch` is the epoch the part run was captured under
    (SceneMemoryStore.rig.rig_epoch at the time); `sweep_rig` the rig the head sweep was taken under."""
    if isinstance(part, (bytes, bytearray)):
        data, name = bytes(part), None
    else:
        try:
            data, name = Path(part).read_bytes(), Path(part).name
        except OSError as exc:
            raise PartSceneRefused(f"{part}: {exc}") from exc
    part_run = pp.load_run(data, name)
    if sweep.pose is None:
        raise PartSceneRefused("the head sweep gave no board pose: " + "; ".join(sweep.warnings))
    if result is None:
        result = pp.analyse(part_run, reference)
    if result.observation.bundle is None or result.observation.bundle.sha256 != part_run.sha256:
        raise PartSceneRefused("the analysis is of another bundle than this part run")
    capture, files = _capture_files(data, part_run.name)
    details = result.details
    level = details.get("measured_at")
    if level is None:
        raise PartSceneRefused("the analysis measured the part at no zoom level: "
                               + "; ".join(sum((details.get("flag_reasons") or {}).values(), [])))
    rig = part_rig(capture, level, sweep_rig, rig_epoch)
    source_pair = _source_pair(files, capture, level, part_run.sha256, captured_utc)

    board = sweep.pose
    w, x, y, z = board.quat_wxyz
    rotation = Rotation.from_quat([x, y, z, w]).as_matrix()
    origin = np.array(board.position_m)
    warnings = list(sweep.warnings) + [NOTE]
    observation = result.observation
    solid = details.get("solid")
    kind = KINDS.get(observation.kind)

    objects, off_board, record_index, position = [], [], None, None
    cell, reach_xy, local = None, None, None
    if kind is None or solid is None:
        warnings.append(f"the part's kind is {observation.kind}: no object is reported, and every cell is unknown")
    else:
        local = np.array([solid["x_mm"], solid["y_mm"]]) / 1000
        height = solid["height_mm"] / 1000
        position = (solid["x_mm"], solid["y_mm"])
        centre = rotation @ np.array([local[0], local[1], height / 2]) + origin
        top = rotation @ np.array([local[0], local[1], height]) + origin
        width_bound = observation.width_mm.bound / 1000
        height_bound = observation.height_mm.bound / 1000
        in_board = np.array([width_bound, width_bound, height_bound / 2])
        half = np.abs(rotation) @ in_board + np.array(board.bounds_m)
        # the reach in board axes, for the cell test: the part's own plus the board pose's bound
        reach_xy = in_board[:2] + (np.abs(rotation).T @ np.array(board.bounds_m))[:2]
        outer = builder.CELL_PITCH_M + builder.CELL_HALF_M
        on_board = bool(np.all(np.abs(local) <= outer))
        if on_board:
            for name in sc.CELL_NAMES:
                centre_xy = np.array([(int(name[1]) - 2) * builder.CELL_PITCH_M,
                                      (2 - int(name[3])) * builder.CELL_PITCH_M])
                if np.all(np.abs(local - centre_xy) + reach_xy <= builder.CELL_HALF_M):
                    cell = name
                    break
        obj = sc.PerceivedObject(
            kind=kind, kind_confidence=round(_kind_confidence(details, level, observation.kind), 4),
            centre_m=tuple(round(float(v), 6) for v in centre), surface_point_m=tuple(round(float(v), 6) for v in top),
            bounds_m=tuple(round(float(v), 6) for v in half), bounds_coverage=builder.BOUNDS_COVERAGE,
            bounds_provisional=True, quat_wxyz=None, yaw_bound_deg=None,
            size_m=tuple(round(v, 6) for v in _size_m(solid)), size_source="measured", cell=cell,
            stereo_samples=0, stereo_coverage=0.0, depth_iqr_m=0.0, source=source_pair,
            calibration_id=rig.calibration_id)
        if on_board:
            objects.append(obj)
            record_index = 0
        else:
            off_board.append(obj)
            warnings.append("the part lies off the board and is listed in off_board")
        if on_board and cell is None:
            warnings.append("the part's centre plus its reach is not inside one square: no cell is assigned")

    nothing_else = not observation.sufficiency.occluded
    cells = []
    for name in sc.CELL_NAMES:
        centre_xy = np.array([(int(name[1]) - 2) * builder.CELL_PITCH_M, (2 - int(name[3])) * builder.CELL_PITCH_M])
        if name == cell:
            cells.append(sc.CellReport(name, kind, 0))
            continue
        touched = local is None or (reach_xy is not None and bool(
            np.all(np.abs(local - centre_xy) <= builder.CELL_HALF_M + reach_xy)))
        if record_index is not None and cell is None and touched:
            cells.append(sc.CellReport(name, "unknown", None))
        elif local is None or not nothing_else:
            cells.append(sc.CellReport(name, "unknown", None))
        else:
            cells.append(sc.CellReport(name, "empty", None))
    if not nothing_else:
        warnings.append("something else may have changed on the board (occluded): the other cells are unknown")

    sha, dirty = code if code is not None else builder.code_identity()
    try:
        scene = sc.PerceivedScene(
            sc.SCHEMA_VERSION, scene_id or uuid.uuid4().hex, created_utc or builder.utc_now(), rig,
            sc.PipelineIdentity(METHOD_SHA256, LABELS, pp.METHOD, "none", "none", sha, dirty),
            board, tuple(cells), tuple(objects), tuple(off_board), tuple(warnings))
    except sc.SceneContractError as exc:
        raise PartSceneRefused(f"the scene is not valid: {exc}") from exc
    record = PartRecord(record_index, observation, position, level, part_run.sha256,
                        details["reference_bundle"]["sha256"], details.get("measurement_calibration"),
                        (details.get("bounds") or {}).get("height_width"))
    bound = None if sweep.yaw_bound_deg is None or not math.isfinite(sweep.yaw_bound_deg) else sweep.yaw_bound_deg
    return PartScene(scene, (record,), sweep.sources if board.source == "head_sweep_fit" else (), bound)
