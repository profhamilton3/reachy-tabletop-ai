"""Score the sim measurement calibration leave-one-scene-out (#84): fit on three scenes, score on the fourth.

    python scripts/grade_part_perception.py --cases <dir> --no-calibration --json uncorrected.json
    python scripts/score_calibration_loso.py --rows uncorrected.json [--json loso.json]

Offline. It reads the grader's UNCORRECTED rows (one analysis per case), so the folds need no new analysis: the
calibration is a subtraction applied after the observation is built (part_perception.analyse rounds the same way,
corrected = round(measured - bias, 2), only on an upright measured part), and every sufficiency flag and bound is
the same with or without it.

For each of the four scenes (black, family, random2026, random7) the bias is fitted, by the shipped file's own rule
(scripts/fit_measurement_calibration.py: the mean error over the upright and yaw cases), on the OTHER three scenes,
then applied to the held-out scene's looks, and configuration E (spec_v2 + rules_v3, the defaults) is run on its 72
upright looks. Note the folds differ from the shipped file in one way: the shipped file never uses the family scene
(geometry there is not for the record), while three of the four folds do, because the owner's rule is "fit on three,
score on the fourth" (2026-11-28). The shipped file is unchanged by this script.

Printed for each scene: the uncorrected numbers, the in-sample numbers (the shipped file, fitted on black,
random2026 and random7, applied to every scene) and the leave-one-scene-out ones.
"""
import argparse
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fit_measurement_calibration as fitter  # noqa: E402
import grade_part_perception as grader  # noqa: E402

from reachy_ai.perception import measurement_calibration as mcal  # noqa: E402
from reachy_ai.reasoner import contract as c  # noqa: E402

SCENES = ("black", "family", "random2026", "random7")
DECIDED = ("accept", "reject", "rework")


def fit_bias(rows: list) -> dict:
    """measurement -> bias (mm), the shipped rule (mean error) over these rows' upright and yaw cases."""
    chosen = [r for r in rows if r["set"] in fitter.SETS]
    return {name: rec["mean_mm"] for name, rec in fitter.fit(chosen).items()}


def corrected(observation: dict, bias: dict) -> dict:
    """The observation as part_perception.analyse would give it with this bias: only an upright measured part."""
    if observation["orientation"] != "upright" or observation["height_mm"] is None:
        return observation
    out = json.loads(json.dumps(observation))
    out["height_mm"]["value"] = round(out["height_mm"]["value"] - bias["height_mm"], 2)
    out["width_mm"]["value"] = round(out["width_mm"]["value"] - bias["width_mm"], 2)
    hole = out["hole"]
    if hole["state"] == "present" and hole["diameter_mm"] is not None:
        hole["diameter_mm"]["value"] = round(hole["diameter_mm"]["value"] - bias["hole_diameter_mm"], 2)
    return out


def errors(rows: list, observation_of) -> dict:
    """measurement -> list of (value - truth), over the rows where it was measured."""
    out = {name: [] for name in mcal.MEASUREMENTS}
    for r in rows:
        o, t = observation_of(r), r["truth"]
        for key in ("height_mm", "width_mm"):
            if o[key] is not None:
                out[key].append(o[key]["value"] - t[key])
        if o["hole"]["state"] == "present" and t["hole"] == "present":
            out["hole_diameter_mm"].append(o["hole"]["diameter_mm"]["value"] - grader.HOLE_MM)
    return out


def summary(values: list) -> dict:
    if not values:
        return {"n": 0}
    return {"n": len(values), "mean": round(statistics.fmean(values), 2),
            "sd": round(statistics.stdev(values), 2) if len(values) > 1 else 0.0}


def decisions(rows: list, observation_of) -> dict:
    """Configuration E on these looks: how many decided, and how many of those as the spec says."""
    decided = right = 0
    for r in rows:
        e = grader.configuration_e(c.Observation.from_dict(observation_of(r)), r["design"])
        if e["disposition"] in DECIDED:
            decided += 1
            right += e["disposition"] == e["spec_disposition"]
    return {"decided": decided, "of": len(rows), "as_spec": right}


def score(rows: list, shipped_bias: dict | None = None) -> dict:
    """Per scene: uncorrected, in-sample (the shipped bias, if given) and leave-one-scene-out numbers."""
    for r in rows:
        if r["measurement_calibration"]["applied"]:
            raise SystemExit(f"{r['variant']}/{r['case']} was analysed WITH the calibration: grade with "
                             "--no-calibration")
    out = {}
    for held in SCENES:
        upright = [r for r in rows if r["variant"] == held and r["set"] == "upright"]
        if not upright:
            continue
        training = [r for r in rows if r["variant"] in SCENES and r["variant"] != held]
        bias = fit_bias(training)
        modes = {"uncorrected": lambda r: r["observation"]}
        if shipped_bias is not None:
            modes["in_sample"] = lambda r, b=shipped_bias: corrected(r["observation"], b)
        modes["loso"] = lambda r, b=bias: corrected(r["observation"], b)
        out[held] = {"loso_bias_mm": bias, "fit_scenes": sorted({r["variant"] for r in training})}
        for mode, observation_of in modes.items():
            out[held][mode] = {"errors": {k: summary(v) for k, v in errors(upright, observation_of).items()},
                               "configuration_e": decisions(upright, observation_of)}
    return out


def table(result: dict) -> str:
    lines = ["| scene | fitted on | bias h / w / hole (mm) | E uncorrected | E in-sample | E leave-one-out |",
             "|---|---|---|---|---|---|"]
    for scene, s in result.items():
        b = s["loso_bias_mm"]

        def e(mode):
            if mode not in s:
                return "-"
            d = s[mode]["configuration_e"]
            return f"{d['decided']} / {d['of']} ({d['as_spec']} as the spec)"

        lines.append(f"| {scene} | {', '.join(s['fit_scenes'])} | {b['height_mm']:+.3f} / {b['width_mm']:+.3f} / "
                     f"{b['hole_diameter_mm']:+.3f} | {e('uncorrected')} | {e('in_sample')} | {e('loso')} |")
    lines += ["", "| scene | measurement | uncorrected | in-sample | leave-one-out |", "|---|---|---|---|---|"]
    for scene, s in result.items():
        for name in mcal.MEASUREMENTS:
            def cell(mode):
                if mode not in s:
                    return "-"
                v = s[mode]["errors"][name]
                return "n=0" if not v["n"] else f"{v['mean']:+.2f} ± {v['sd']:.2f} ({v['n']})"
            lines.append(f"| {scene} | {name} | {cell('uncorrected')} | {cell('in_sample')} | {cell('loso')} |")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--rows", type=Path, required=True, help="grade_part_perception.py --no-calibration --json output")
    ap.add_argument("--calibration", type=Path, default=mcal.SIM_FILE,
                    help="the shipped file, for the in-sample column (default: the analyser's)")
    ap.add_argument("--json", type=Path)
    args = ap.parse_args(argv)
    rows = json.loads(args.rows.read_text())
    result = score(rows, mcal.load(args.calibration).bias_mm)
    print(table(result))
    if args.json:
        args.json.write_text(json.dumps(result, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
