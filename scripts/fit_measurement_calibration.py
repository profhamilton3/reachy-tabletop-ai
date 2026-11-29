"""Fit the sim measurement calibration (#84): one additive bias per measurement, from DEVELOPMENT sim cases.

    python3 scripts/fit_measurement_calibration.py --cases <dir>
        --out config/perception/measurement_calibration_sim_v2.yaml [--version sim_v2]

Reuses the grader's functions (scripts/grade_part_perception.py): each case is built into its offline bundle (a
deterministic SHA-256), analysed WITHOUT the calibration, and compared with the simulator's truth.v1.

Fit rule: bias = MEAN error (measured - truth) over the upright and yaw (turned) cases of the black, random2026 and
random7 scenes (the geometry-for-the-record scenes; family is excluded as in the grader's convention), each
measurement over the cases where it was measured (hole diameter: holed parts read `present`).

NEVER fit on a held-out combination of config/disposition/split_v0.yaml: render only development cases
(scripts/sim_render_part_cases.py excludes the held-out ones) and pass only those here.
"""
import argparse
import statistics
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grade_part_perception as grader  # noqa: E402

from reachy_ai.perception import measurement_calibration as mcal  # noqa: E402
from reachy_ai.perception import part_perception as pp  # noqa: E402

SCENES = ("black", "random2026", "random7")
SETS = ("upright", "yaw")
DATE = "2026-11-28"
VERSION = "sim_v2"  # sim_v1 (silhouette-solid-fit.v1) stays in config/perception for its hash
RULE = ("bias = the MEAN error (measured - truth) over the upright and yaw (turned) cases of the black, random2026 "
        "and random7 scenes (the family scene is excluded, as in the grader's convention), each measurement over "
        "the cases where it was measured (hole_diameter_mm: holed parts whose hole was read `present`). The "
        "analyser subtracts it: corrected = measured - bias.")
WARNING = ("PROVISIONAL, source sim. Fitted on DEVELOPMENT sim cases only. It must NEVER be fitted on a held-out "
           "split_v0 combination (config/disposition/split_v0.yaml), and the numbers it gives on the cases it was "
           "fitted on are optimistic. No robot calibration exists; a robot capture is never corrected.")


def errors_of(rows: list) -> dict:
    out = {name: [] for name in mcal.MEASUREMENTS}
    for r in rows:
        observation, truth = r["observation"], r["truth"]
        for key in ("height_mm", "width_mm"):
            if observation[key] is not None:
                out[key].append(observation[key]["value"] - truth[key])
        hole = observation["hole"]
        if hole["state"] == "present" and truth["hole"] == "present":
            out["hole_diameter_mm"].append(hole["diameter_mm"]["value"] - grader.HOLE_MM)
    return out


def git(*args) -> str:
    root = Path(__file__).resolve().parents[1]
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True, cwd=root).stdout.strip()


def fit(rows: list) -> dict:
    record = {}
    for name, values in errors_of(rows).items():
        if not values:
            raise SystemExit(f"no case measured {name}: cannot fit")
        record[name] = {"n": len(values), "mean_mm": round(statistics.fmean(values), 3),
                        "median_mm": round(statistics.median(values), 3),
                        "sd_mm": round(statistics.stdev(values) if len(values) > 1 else 0.0, 3)}
    return record


def document(rows: list, version: str = VERSION) -> dict:
    record = fit(rows)
    return {"schema_version": mcal.SCHEMA_VERSION, "version": version, "source": "sim", "provisional": True,
            "date": DATE, "rule": RULE, "warning": WARNING,
            "analyser": {"method": pp.METHOD, "git_commit": git("rev-parse", "HEAD"),
                         "working_tree_dirty": bool(git("status", "--porcelain", "--untracked-files=no"))},
            "scenes": list(SCENES),
            "bias_mm": {name: record[name]["mean_mm"] for name in mcal.MEASUREMENTS},
            "fit": record,
            "cases": [{"case": f"{r['variant']}/{r['case']}", "part_bundle_sha256": r["part_bundle_sha256"]}
                      for r in sorted(rows, key=lambda r: (r["variant"], r["case"]))]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cases", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--version", default=VERSION)
    args = ap.parse_args(argv)
    jobs = grader.make_jobs(args.cases, calibrate=False, variants=SCENES, sets=SETS, blurred=False)
    rows = grader.run_jobs(jobs, args.workers)
    doc = document(rows, args.version)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("# Sim measurement calibration (#84). Written by scripts/fit_measurement_calibration.py; do "
                        "not edit by hand.\n" + yaml.safe_dump(doc, sort_keys=False, width=110))
    mcal.load(args.out)  # the file must pass its own loader
    print(yaml.safe_dump({k: doc[k] for k in ("bias_mm", "fit")}, sort_keys=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
