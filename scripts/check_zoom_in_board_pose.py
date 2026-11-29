"""Board-pose error at zoom IN against the simulator's truth: the grid finder versus the pose derived from zoom OUT
(owner, 2026-11-29, #84/#80). Offline; no live sim, no network, no motion.

    python scripts/check_zoom_in_board_pose.py --renders <root> --truth <camera_truth.json> [--measure] [--out f.json]

`--renders` holds the empty boards as scripts/sim_render_part_cases.py writes them, one folder per head pose
(<root>/<head pose>/<scene>/_empty); `--truth` is scripts/sim_camera_truth.py's output for the same head poses and
sim. For every head pose, scene and eye:
  - the finder's pose at OUT and at IN (when it finds the board), and the derived IN pose
    (part_geometry.board_pose_at_zoom of the OUT pose with the IN lens: what part_perception uses when the finder
    misses the board at IN);
  - each against the true pose: camera position (mm), rotation (deg), and reprojection at IN, in px, of the taped
    grid's corners on the table (z = 0) and of the same points 70 mm up (a tall part's top face), mean and max.

`--measure` also analyses every clear upright and turned spec-part look of `<root>/board_view` (where the finder
finds the board at IN) twice, once with the finder's IN pose and once with the derived one, and compares the
heights and widths with sim truth. The derived run is made by making the finder miss the board at IN, so it takes
exactly the analyser's own derived path.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import derive_stereo_calibration as dsc  # noqa: E402

from reachy_ai.perception import part_geometry as pg  # noqa: E402

EYES = ("left", "right")
TOP_FACE_M = 0.070
FIRST_POSE = "board_view"


def grid_points(half: float) -> np.ndarray:
    """The corners of the nine taped squares on the table plane, board frame."""
    out = []
    for (r, c), centre in dsc.board_cells().items():
        for sx in (-1, 1):
            for sy in (-1, 1):
                out.append((centre[0] + sx * half, centre[1] + sy * half, 0.0))
    return np.array(out)


def pose_error(pose: pg.BoardPoseEye, truth: dict, lens_in: pg.EyeLens) -> dict:
    rvec, tvec = np.array(truth["rvec"], float), np.array(truth["tvec"], float)
    true_rotation = cv2.Rodrigues(rvec)[0]
    position = np.linalg.norm(pose.camera_position() - np.array(truth["camera_position_board_m"])) * 1000
    relative = pose.rotation @ true_rotation.T
    angle = math.degrees(math.acos(max(-1.0, min(1.0, (np.trace(relative) - 1) / 2))))
    points = grid_points(pose.half_m)
    out = {"camera_position_mm": round(float(position), 2), "rotation_deg": round(angle, 3)}
    for name, z in (("table", 0.0), ("top_70mm", TOP_FACE_M)):
        p = points + [0.0, 0.0, z]
        mine = cv2.projectPoints(p, pose.rvec, pose.tvec, lens_in.source, lens_in.distortion)[0].reshape(-1, 2)
        true = cv2.projectPoints(p, rvec, tvec, lens_in.source, lens_in.distortion)[0].reshape(-1, 2)
        error = np.linalg.norm(mine - true, axis=1)
        out[f"reprojection_in_{name}_px"] = {"mean": round(float(error.mean()), 3), "max": round(float(error.max()), 3)}
    return out


def board_poses(renders: Path, truth: dict) -> list:
    rows = []
    for pose_name, entry in truth["head_poses"].items():
        for scene_dir in sorted((renders / pose_name).iterdir()):
            empty = scene_dir / "_empty"
            if not (empty / "case.json").exists():
                continue
            case = json.loads((empty / "case.json").read_text())
            if case["neck_deg"] != entry["neck_deg"]:
                raise SystemExit(f"{empty}: rendered at {case['neck_deg']}, the truth is at {entry['neck_deg']}")
            for eye in EYES:
                lens_out, lens_in = pg.eye_lens("sim", "OUT", eye), pg.eye_lens("sim", "IN", eye)
                row = {"head_pose": pose_name, "scene": scene_dir.name, "eye": eye}
                found = {}
                for zoom, lens in (("OUT", lens_out), ("IN", lens_in)):
                    image = cv2.imread(str(empty / f"{zoom}_{eye}.jpg"), cv2.IMREAD_COLOR)
                    try:
                        found[zoom] = pg.fit_board(image, lens, "sim")
                    except pg.BoardNotFound as exc:
                        found[zoom] = None
                        row[f"finder_{zoom}_missed"] = str(exc)
                t = entry["eyes"][eye]
                if found["OUT"] is not None:
                    row["finder_OUT"] = {**pose_error(found["OUT"], t, lens_in),
                                         "rms_px": round(found["OUT"].rms_px, 3)}
                    derived = pg.board_pose_at_zoom(found["OUT"], lens_in, "sim")
                    row["derived_IN"] = pose_error(derived, t, lens_in)
                if found["IN"] is not None:
                    row["finder_IN"] = {**pose_error(found["IN"], t, lens_in), "rms_px": round(found["IN"].rms_px, 3)}
                rows.append(row)
    return rows


# ---------------------------------------------------------------- --measure

def _measure(job):
    """One look analysed with the finder's IN pose, or (derived=True) with the finder made to miss at IN."""
    import grade_part_perception as grader
    folder, reference, family_rgba, derived = job
    cv2.setNumThreads(1)
    if derived:
        real = pg.fit_board
        f_in = pg.sim_zoom_focal_px("IN")

        def fit_board(image, lens, source):
            if abs(lens.pinhole[0, 0] - f_in) < 1e-6:
                raise pg.BoardNotFound("made to miss at zoom IN (check_zoom_in_board_pose --measure)")
            return real(image, lens, source)

        pg.fit_board = fit_board
    try:
        row = grader.grade_one((folder, reference, family_rgba, 0.0, True))
    finally:
        if derived:
            pg.fit_board = real
    o, d = row["observation"], row["details"]
    return {"case": f"{row['variant']}/{row['case']}", "derived": derived, "measured_at": d["measured_at"],
            "path": d["levels"]["IN"].get("board_pose_path"),
            "height_err_mm": None if o["height_mm"] is None else round(o["height_mm"]["value"]
                                                                       - row["truth"]["height_mm"], 3),
            "width_err_mm": None if o["width_mm"] is None else round(o["width_mm"]["value"]
                                                                     - row["truth"]["width_mm"], 3),
            "height_in_bound": None if o["height_mm"] is None else
            abs(o["height_mm"]["value"] - row["truth"]["height_mm"]) <= o["height_mm"]["bound"],
            "width_in_bound": None if o["width_mm"] is None else
            abs(o["width_mm"]["value"] - row["truth"]["width_mm"]) <= o["width_mm"]["bound"],
            "kind_ok": o["kind"] == row["truth"]["kind"], "hole_ok": o["hole"]["state"] == row["truth"]["hole"],
            "flags": sorted(k for k, v in o["sufficiency"].items() if v)}


def measure(renders: Path, workers: int) -> dict:
    import grade_part_perception as grader
    root = renders / FIRST_POSE
    jobs = []
    family_rgba = {}  # as run_dev_trials.Renders: the family colours, for the grader's colour names
    for folder in sorted((root / "family").glob("up_*_r2c2")):
        case = json.loads((folder / "case.json").read_text())
        family_rgba[grader.FAMILY_NAMES[case["design"][4:6]]] = case["rgba"][:3]
    empty_labels = {"design_id": "empty", "orientation": None, "top_face_visible": None, "observation": None}
    for scene in ("black", "family", "random2026", "random7"):
        empty = json.loads((root / scene / "_empty" / "case.json").read_text())
        reference = grader.bundle(root / scene / "_empty", {**empty, "case": "empty"}, empty_labels)
        for folder in sorted((root / scene).iterdir()):
            if folder.name.startswith(("up_", "yaw_")):
                jobs += [(str(folder), reference, family_rgba, False), (str(folder), reference, family_rgba, True)]
    with ProcessPoolExecutor(workers) as pool:
        rows = list(pool.map(_measure, jobs, chunksize=4))
    out = {}
    for derived in (False, True):
        mine = [r for r in rows if r["derived"] == derived]
        if derived and any(r["path"] != {"left": "derived_from_out", "right": "derived_from_out"} for r in mine):
            raise SystemExit("a derived run did not take the derived path")
        h = np.array([r["height_err_mm"] for r in mine if r["height_err_mm"] is not None])
        w = np.array([r["width_err_mm"] for r in mine if r["width_err_mm"] is not None])
        out["derived_IN" if derived else "finder_IN"] = {
            "looks": len(mine), "measured_at_IN": sum(r["measured_at"] == "IN" for r in mine),
            "height_err_mm": {"mean": round(float(h.mean()), 3), "mean_abs": round(float(np.abs(h).mean()), 3),
                              "p95_abs": round(float(np.percentile(np.abs(h), 95)), 3),
                              "max_abs": round(float(np.abs(h).max()), 3)},
            "width_err_mm": {"mean": round(float(w.mean()), 3), "mean_abs": round(float(np.abs(w).mean()), 3),
                             "p95_abs": round(float(np.percentile(np.abs(w), 95)), 3),
                             "max_abs": round(float(np.abs(w).max()), 3)},
            "height_in_bound": sum(bool(r["height_in_bound"]) for r in mine),
            "width_in_bound": sum(bool(r["width_in_bound"]) for r in mine),
            "kind_ok": sum(r["kind_ok"] for r in mine), "hole_ok": sum(r["hole_ok"] for r in mine),
            "any_flag": sum(bool(r["flags"]) for r in mine)}
    pairs = {}
    for r in rows:
        pairs.setdefault(r["case"], {})[r["derived"]] = r
    dh = np.array([p[True]["height_err_mm"] - p[False]["height_err_mm"] for p in pairs.values()
                   if p[True]["height_err_mm"] is not None and p[False]["height_err_mm"] is not None])
    dw = np.array([p[True]["width_err_mm"] - p[False]["width_err_mm"] for p in pairs.values()
                   if p[True]["width_err_mm"] is not None and p[False]["width_err_mm"] is not None])
    out["derived_minus_finder"] = {"height_mm": {"mean": round(float(dh.mean()), 3),
                                                 "max_abs": round(float(np.abs(dh).max()), 3)},
                                   "width_mm": {"mean": round(float(dw.mean()), 3),
                                                "max_abs": round(float(np.abs(dw).max()), 3)},
                                   "flags_differ": sum(p[True]["flags"] != p[False]["flags"] for p in pairs.values()),
                                   "hole_differs": sum(p[True]["hole_ok"] != p[False]["hole_ok"]
                                                       for p in pairs.values())}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--renders", type=Path, required=True)
    ap.add_argument("--truth", type=Path, required=True)
    ap.add_argument("--measure", action="store_true")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    truth = json.loads(args.truth.read_text())
    rows = board_poses(args.renders, truth)
    # the empty board is the same in every scene: one row per head pose and eye unless they differ
    unique = {}
    for r in rows:
        key = (r["head_pose"], r["eye"], json.dumps({k: v for k, v in r.items() if k not in ("scene",)},
                                                    sort_keys=True))
        unique.setdefault(key, {**r, "scenes": []})["scenes"].append(r["scene"])
    result = {"truth": str(args.truth), "renders": str(args.renders), "mujoco": truth.get("mujoco"),
              "board_poses": [{k: v for k, v in r.items() if k != "scene"} for r in unique.values()]}
    if args.measure:
        result["measure_board_view"] = measure(args.renders, args.workers)
    text = json.dumps(result, indent=1)
    if args.out:
        args.out.write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
