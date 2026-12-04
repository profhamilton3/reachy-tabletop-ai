"""Validate the analyser's robot_body cause against the sim's robot-geometry segmentation (S1b, sim #271).

    python3 sim_render_part_cases.py --sim-repo ../reachy-1-2-sim --out /tmp/arm_parked --variants black \\
        --sets upright --arm-parked --robot-segmentation
    python3 scripts/validate_robot_body.py --cases /tmp/arm_parked --json robot_body.json [--strip-arm]

Offline. For each rendered case it builds the capture bundle the viewer would write (with the arm joint angles the
render read back, as `arm_context`), runs the real analyser, and compares what it says about the arm with the
render's own labels (seg_<zoom>_<eye>.png: 1 part, 2 right arm, 3 rest of the robot), at the zoom the analyser
measured at:
  * truth state: "robot_body" when, in either eye, the arm's labelled pixels inside the part's labelled mask grown by
    the analyser's own DILATE_PX reach MIN_OVERLAP_PX; else "clear". The analyser never sees the labels.
  * agreement, false positives (analyser robot_body, truth clear), false negatives, and the projected arm's pixel
    count against the labelled arm's per eye.
  * --strip-arm removes the joint angles from every bundle: every case must then say "unknown".
The head, the chest and the left arm are labelled 3 and not modelled by the analyser: they are not part of the truth.
"""
import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grade_part_perception as grader  # noqa: E402

from reachy_ai.perception import part_perception as pp  # noqa: E402
from reachy_ai.perception import robot_body as rb  # noqa: E402

EYES = ("left", "right")


def truth_state(folder: Path, zoom: str) -> dict:
    eyes = {}
    for eye in EYES:
        labels = cv2.imread(str(folder / f"seg_{zoom}_{eye}.png"), cv2.IMREAD_GRAYSCALE)
        part, arm = labels == 1, labels == 2
        eyes[eye] = {"arm_px": int(arm.sum()), "part_px": int(part.sum()), "overlap_px": rb.overlap_px(arm, part)}
    hit = any(entry["overlap_px"] >= rb.MIN_OVERLAP_PX for entry in eyes.values())
    return {"state": "robot_body" if hit else "clear", "eyes": eyes}


def one(job) -> dict:
    cv2.setNumThreads(1)
    folder, strip = job
    folder = Path(folder)
    case = json.loads((folder / "case.json").read_text())
    empty_folder = folder.parent / (f"_empty@{case['look']['empty_reference']}" if "look" in case else "_empty")
    empty = json.loads((empty_folder / "case.json").read_text())
    reference = grader.bundle(empty_folder, {**empty, "case": "empty"},
                              {"design_id": "empty", "orientation": None, "top_face_visible": None,
                               "observation": None})
    if strip:
        case.pop("arm_deg", None)
    labels = {"design_id": case["design"], "orientation": "upright", "top_face_visible": True,
              "observation": "occluded" if case["set"] == "occluded" else "clear", "spot": case["placement"]["cell"]}
    result = pp.analyse(grader.bundle(folder, case, labels), reference)
    mine = result.details["robot_body"]
    row = {"case": case["case"], "cell": case["placement"]["cell"], "design": case["design"],
           "measured_at": result.details["measured_at"], "analyser": mine,
           "flags": sorted(result.details["causes"]),
           "cause_attached": sorted(flag for flag, entries in result.details["causes"].items()
                                    if any(e["code"] == "robot_body" for e in entries))}
    if result.details["measured_at"]:
        row["truth"] = truth_state(folder, result.details["measured_at"])
    return row


def report(rows: list) -> dict:
    known = [r for r in rows if r["analyser"]["state"] != "unknown" and "truth" in r]
    pair = lambda r: (r["analyser"]["state"], r["truth"]["state"])  # noqa: E731
    out = {"cases": len(rows), "unknown": sum(r["analyser"]["state"] == "unknown" for r in rows),
           "unmeasured": sum("truth" not in r for r in rows), "compared": len(known),
           "agree": sum(pair(r)[0] == pair(r)[1] for r in known),
           "truth_robot_body": sum(r["truth"]["state"] == "robot_body" for r in known),
           "false_positives": [r["case"] for r in known if pair(r) == ("robot_body", "clear")],
           "false_negatives": [r["case"] for r in known if pair(r) == ("clear", "robot_body")],
           "cause_attached": sum(bool(r["cause_attached"]) for r in rows),
           "cause_attached_while_truth_clear": [r["case"] for r in known if r["cause_attached"]
                                                and r["truth"]["state"] == "clear"],
           "truth_robot_body_but_no_flag_raised": [r["case"] for r in known if r["truth"]["state"] == "robot_body"
                                                   and not {"occluded", "feature_not_visible"} & set(r["flags"])]}
    ratios = [r["analyser"]["eyes"][e]["arm_px"] / r["truth"]["eyes"][e]["arm_px"] for r in known for e in EYES
              if r["truth"]["eyes"][e]["arm_px"] >= 200]
    if ratios:
        out["arm_px_projected_over_labelled"] = {"n": len(ratios), "median": round(float(np.median(ratios)), 3),
                                                 "p10": round(float(np.percentile(ratios, 10)), 3),
                                                 "p90": round(float(np.percentile(ratios, 90)), 3)}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cases", type=Path, required=True)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--strip-arm", action="store_true", help="remove the joint angles: every case must be unknown")
    args = ap.parse_args(argv)
    rows = []
    for variant in sorted(p for p in args.cases.iterdir() if p.is_dir()):
        jobs = [(str(f), args.strip_arm) for f in sorted(variant.iterdir())
                if f.is_dir() and not f.name.startswith("_empty")]
        with ProcessPoolExecutor(args.workers) as pool:
            rows += list(pool.map(one, jobs))
    summary = report(rows)
    print(json.dumps(summary, indent=1))
    if args.json:
        args.json.write_text(json.dumps({"summary": summary, "rows": rows}, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
