"""S5 (#132, sim #271): export the per-case results of the S5 runs as compact CSV and a manifest (docs/results/s5/).

    python scripts/s5_export_results.py --root outputs/dev_trials --out docs/results/s5

Reads the s5-<arm>-E and s5-rest-F run folders (decisions.sqlite, decisions_passive.sqlite, looks.json, summary.json,
ai.json); renders nothing, calls nothing. No host paths, no key."""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from pathlib import Path

ARMS = ("rest", "v0", "v1")


def finals(db: Path, config: str) -> dict:
    """case_id -> (looks, disposition_or_refusal, route, reference) of the config's last decision for the case."""
    con = sqlite3.connect(db)
    q = ("select d.request_id, d.disposition, d.refusal, d.remeasure_route, o.reference_disposition,"
         " o.reference_refusal from decisions d left join outcomes o using(decision_id) where d.configuration=?")
    last: dict = {}
    for rid, disp, ref, route, rdisp, rref in con.execute(q, (config,)):
        case, idx = rid.rsplit("#", 1)
        if case not in last or int(idx) > last[case][0]:
            last[case] = (int(idx), disp or f"refused:{ref}", route or "", rdisp or f"refused:{rref}")
    con.close()
    return {c: (v[0] + 1, v[1], v[2], v[3]) for c, v in last.items()}


def write(path: Path, header: list, rows: list) -> None:
    with path.open("w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def export_arm(root: Path, out: Path, arm: str) -> dict:
    run = root / f"s5-{arm}-E"
    passive = finals(run / "decisions_passive.sqlite", "E")
    active = finals(run / "decisions.sqlite", "E")
    fact = finals(root / "s5-rest-F" / "decisions.sqlite", "F") if arm == "rest" else {}
    cases = json.loads((run / "looks.json").read_text())
    head = ["case_id", "condition", "design", "piece", "truth", "e_passive_looks", "e_passive_final",
            "e_passive_route", "e_active_looks", "e_active_final", "e_active_route"]
    if fact:
        head += ["f_active_looks", "f_active_final", "f_active_route"]
    rows, look_rows = [], []
    for c in cases:
        cid = c["case_id"]
        p, a = passive[cid], active[cid]
        row = [cid, c["condition"], c["design"], c["piece"] or "", a[3], p[0], p[1], p[2], a[0], a[1], a[2]]
        if fact:
            row += [fact[cid][0], fact[cid][1], fact[cid][2]]
        rows.append(row)
        for lk in c["looks"]:
            s = lk["served"] or {}
            n = lk["neck"] or {}
            ms = lk["modelled_s"] or {}
            look_rows.append([cid, lk["index"], lk["pose"], n.get("neck_roll", ""), n.get("neck_pitch", ""),
                              n.get("neck_yaw", ""), s.get("source", "first_look"), s.get("action", ""),
                              s.get("row", ""), s.get("variant", ""), s.get("rule_id", ""),
                              s.get("plan_look_id") or "", ms.get("total_s", ""), lk["measured_at"],
                              ";".join(lk["flags"])])
    write(out / f"{arm}_cases.csv", head, rows)
    write(out / f"{arm}_looks.csv",
          ["case_id", "look", "pose", "neck_roll", "neck_pitch", "neck_yaw", "source", "action", "looks_row",
           "variant", "rule_id", "plan_look_id", "modelled_s", "measured_at", "flags"], look_rows)
    return json.loads((run / "summary.json").read_text())["meta"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="outputs/dev_trials")
    ap.add_argument("--out", default="docs/results/s5")
    args = ap.parse_args()
    root, out = Path(args.root), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    metas = {arm: export_arm(root, out, arm) for arm in ARMS}
    m = metas["rest"]
    ai = json.loads((root / "s5-rest-F" / "ai.json").read_text())
    manifest = {
        "note": "Development numbers on simulator renders. Renders are not committed.",
        "date": "2026-12-04",
        "sim_commit": "c46f4e4",
        "code_sha": {arm: metas[arm]["code_sha"] for arm in ARMS},
        "looks_v0_sha256": m["active"]["looks_table"]["sha256"],
        "look_plan_sha256": m["active"]["plan_sha256"],
        "rules": m["rules"], "spec": m["spec"], "split": m["split"],
        "measurement_calibration": m["measurement_calibration"],
        "arm_poses_deg": {
            "rest": "the arm as the sim starts it",
            "d5_parked_v0": {"shoulder_pitch": 11.01, "shoulder_roll": 0.18, "arm_yaw": -3.88, "elbow_pitch": -103.02,
                             "forearm_yaw": -2.03, "wrist_pitch": -4.63, "wrist_roll": 30.46},
            "d5_parked_v1": {"shoulder_pitch": 8.88, "shoulder_roll": -0.61, "arm_yaw": 4.43, "elbow_pitch": -107.71,
                             "forearm_yaw": -1.27, "wrist_pitch": 4.0, "wrist_roll": 31.77},
        },
        "seeds": {"summary_sample_seed": m["sample"]["seed"], "sample": m["sample"]["sample"],
                  "cases": m["cases"], "random_variants": ["random2026", "random7"],
                  "pool": "pool_black, pool_family, --random-seeds"},
        "api": {"model_id": ai["model_id"], "prompt": ai["prompts"]["F"], "spec_block": ai["spec_block"],
                "calls": ai["calls_made"], "spent_usd": ai["spent_usd"], "max_usd": ai["max_usd"],
                "configuration": "F-active, arm at rest only"},
        "wall_time": {"projected": None, "actual_start_local": "2026-12-04 00:35",
                      "actual_end_local": "2026-12-04 05:57",
                      "note": "start/end are the first and last run artefacts' file times, all runs including "
                              "renders and the F run; no pre-run projection was recorded in the repo or run folders, "
                              "so the projected figure is not available"},
        "columns": {"truth": "reference disposition from the sim's truth", "*_final": "disposition or refused:<code>",
                    "*_route": "remeasure route at the final decision", "looks": "looks used when decided"},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
