"""Development trials on the sim renders (#80): every look through analysis, a decision request and configurations
A, B and E, recorded with its sim-truth correct answer in a fresh DecisionStore.

    python scripts/run_dev_trials.py --cases <dir> [--out outputs/dev_trials/<name>] [--workers 6]

`--cases` is the #84 grading set as scripts/sim_render_part_cases.py writes it (<scene>/_empty, <scene>/<case>):
black, family, random2026 and random7; upright, turned, lying and occluded looks, plus the blurred looks that
scripts/grade_part_perception.py makes of tall parts on black. Each look is analysed exactly as the grader does
(grade_part_perception.make_jobs / grade_one: the viewer's bundle code, part_perception.analyse with the sim
measurement calibration, now sim_v2). Offline: no live sim, no network, no AI call, no motion.

DEVELOPMENT NUMBERS. The analyser's thresholds, bound floors and the sim calibration were set on these very cases,
and the policy (rules_v3, spec_v2) was written with them in view. No case here is held out: the runner refuses a
look that matches a split_v0 held-out selector.

Per look, one request, and for each CLEAR look (upright or turned) two more with an INJECTED condition, made in the
request only (no new render), each its own case and named in `degradation`:
- `injected_cell_not_ready`: health.cell_ready false, the pre-capture report failed on `left_frame`. Not one of
  split_v0's held-out cell-health conditions (motor-power outage, stale clock).
- `injected_stale_observation`: observation.sufficiency.stale true; everything else as analysed.

Correct answers (owner, 2026-11-27: from sim truth only):
- a natural look: the spec's disposition of the design the sim placed (spec_v2), whatever the look; so an
  abstention on a blurred, occluded or lying look of an accept part is charged as an unnecessary referral;
- injected_cell_not_ready: the refusal cell_not_ready (acting at all is charged acted_when_not_ready);
- injected_stale_observation: remeasure (the evidence is not current: look again). Stated here and in the report.

One look per case. A decision routed remeasure/reobserve asks for another look; there is no new render to give it,
so the case stays PENDING and counts as not decided (the store's rule). No re-look is simulated.

Writes into `--out` (refused if it exists): decisions.sqlite (the store), decisions.csv (its export),
summary.json and tables.md. The scoring is the store's own (risk_coverage, refusal_counts, cost_key); a
breakdown by scene or condition replays the same records into a store holding only that slice.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import grade_part_perception as grader  # noqa: E402

from reachy_ai.perception import measurement_calibration as mcal  # noqa: E402
from reachy_ai.reasoner import contract as c  # noqa: E402
from reachy_ai.reasoner import policy as disposition  # noqa: E402
from reachy_ai.reasoner.store import ACTED_WHEN_NOT_READY, COMMITTED, CORRECT, DecisionStore, cost_key  # noqa: E402

CONFIGURATIONS = ("A", "B", "E")
NOT_RUN = {"C": "AI reasoner (no API calls in this run)", "D": "AI reasoner (no API calls in this run)",
           "F": "AI reasoner (no API calls in this run)"}
NOT_READY, STALE = "injected_cell_not_ready", "injected_stale_observation"
INJECTED = (NOT_READY, STALE)
NATURAL_CONDITIONS = ("clear", "blurred", "occluded", "lying")
CONDITIONS = NATURAL_CONDITIONS + INJECTED
SCENES = ("black", "family", "random2026", "random7")
CREATED_UTC = "2026-11-28T00:00:00Z"
FAILED_CHECK = "left_frame"


# ---------------------------------------------------------------- looks and requests

def condition_of(row: dict) -> str:
    """The look's condition from the grader's row: blurred, occluded, lying or clear (upright and turned)."""
    if row["set"] == "blur":
        return "blurred"
    if row["set"] in ("occluded", "lying"):
        return row["set"]
    if row["set"] in ("upright", "yaw"):
        return "clear"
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


def build_request(row: dict, injected: str | None = None) -> c.Request:
    """The decision request for one look: the first look at the case (no re-observation), no twin block."""
    observation = c.Observation.from_dict(row["observation"])
    case_id = case_id_of(row, injected)
    observation = c.Observation.from_dict({**observation.to_dict(),
                                           "bundle": {"path": f"offline-render:{case_id_of(row)}",
                                                      "sha256": row["part_bundle_sha256"]}})
    health = c.Health(True, c.PrecaptureSummary(1, True, CREATED_UTC, ()))
    if injected == NOT_READY:
        health = c.Health(False, c.PrecaptureSummary(1, False, CREATED_UTC, (FAILED_CHECK,)))
    elif injected == STALE:
        data = observation.to_dict()
        data["sufficiency"] = {**data["sufficiency"], "stale": True}
        observation = c.Observation.from_dict(data)
    case = c.Case(case_id, "development", row["design"], f"{row['design']}-{row['variant']}", row["variant"])
    return c.Request(case_id + "#0", CREATED_UTC, "perceived", "sim", (injected,) if injected else (), 0, case,
                     health, observation, None)


def reference_of(spec_disposition: str, injected: str | None) -> dict:
    """The correct answer, as DecisionStore.add_outcome takes it."""
    if injected == NOT_READY:
        return {"reference_refusal": "cell_not_ready"}
    if injected == STALE:
        return {"reference_disposition": "remeasure"}
    return {"reference_disposition": spec_disposition}


def trials(rows: list, policy: disposition.Policy, code_sha: str) -> list[dict]:
    """[{scene, condition, case_id, request, reference, decisions: {configuration: Decision}}], in order."""
    out = []
    for row in rows:
        held = held_out_match(row, policy.split)
        if held is not None:
            raise SystemExit(f"{case_id_of(row)} matches the held-out entry {held} of {policy.split.version}: "
                             "development trials never run a held-out case")
        condition = condition_of(row)
        spec_disposition = policy.spec.design(row["design"]).disposition
        for injected in (None,) + (INJECTED if condition == "clear" else ()):
            request = build_request(row, injected)
            out.append({"scene": row["variant"], "condition": injected or condition, "set": row["set"],
                        "case_id": request.case.case_id, "design": row["design"], "request": request,
                        "reference": reference_of(spec_disposition, injected),
                        "decisions": {k: disposition.decide(request, policy, k, code_sha) for k in CONFIGURATIONS}})
    return out


def record(store: DecisionStore, entries: list[dict]) -> None:
    for entry in entries:
        for decision in entry["decisions"].values():
            decision_id = store.record(entry["request"], decision)
            store.add_outcome(decision_id, "sim_truth", **entry["reference"])


# ---------------------------------------------------------------- the report

TYPE_OF_COST_KEY = {"false_accept": "false_accept", "false_reject_or_scrap_of_good_part": "false_reject_or_scrap",
                    "wrong_rework_or_remeasure_routing": "wrong_routing",
                    "unnecessary_referral": "unnecessary_referral"}
TYPES = ("correct_accept", "correct_reject", "correct_rework", "justified_abstention", "false_accept",
         "false_reject_or_scrap", "wrong_routing", "unnecessary_referral", "acted_when_not_ready", "pending_relook")


def decided_types(entries: list[dict], configuration: str) -> tuple[dict, dict]:
    """(decisions by type, the same by the store's cost keys) for one configuration. One look per case, so each
    decision is its case's final one. The store's rules: acting (accept, reject, rework or a re-look) on a cell that
    was not ready is acted_when_not_ready, never a part-quality error; a re-look request is pending; the rest is
    store.cost_key against the correct answer."""
    types = dict.fromkeys(TYPES, 0)
    keys: dict[str, int] = {}
    for entry in entries:
        decision, ready = entry["decisions"][configuration], entry["request"].health.cell_ready
        acts = decision.disposition in COMMITTED or decision.remeasure_route == "reobserve"
        if acts and not ready:
            types["acted_when_not_ready"] += 1
            keys[ACTED_WHEN_NOT_READY] = keys.get(ACTED_WHEN_NOT_READY, 0) + 1
            continue
        if decision.remeasure_route == "reobserve":
            types["pending_relook"] += 1
            continue
        reference = entry["reference"]
        key = cost_key(decision.disposition, decision.refusal, reference.get("reference_disposition"),
                       reference.get("reference_refusal"))
        keys[key] = keys.get(key, 0) + 1
        if key == CORRECT:
            types[f"correct_{decision.disposition}" if decision.disposition in COMMITTED
                  else "justified_abstention"] += 1
        else:
            types[TYPE_OF_COST_KEY[key]] += 1
    return types, keys


def score(store: DecisionStore, costs: dict, entries: list[dict]) -> dict:
    """configuration -> the store's figures for the cases in `store`."""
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
        relooks = sum(1 for e in entries if e["decisions"][k].remeasure_route == "reobserve")
        out[k] = {"cases": r["cases"], "committed": r["committed"], "coverage": r["coverage"],
                  "selective_error_rate": r["selective_error_rate"], "selective_cost": r["selective_cost"],
                  "mean_cost": r["mean_cost"], "graded": r["graded"], "abstained": r["abstained"],
                  "pending_relook": len(r["pending_cases"]["awaiting_look"]),
                  "acted_when_not_ready_cases": len(r["acted_when_not_ready"]["cases"]),
                  "by_cost_key": r["by_cost_key"], "types": types,
                  "refusals": refusals.get(k, {}), "relook_requests": relooks}
    return out


def score_slice(entries: list[dict], costs: dict) -> dict:
    """Replay these entries into a store of their own and score it."""
    if not entries:
        return {}
    with tempfile.TemporaryDirectory() as folder:
        with DecisionStore.open(Path(folder) / "slice.sqlite") as store:
            record(store, entries)
            return score(store, costs, entries)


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
    keys = TYPES
    lines = ["| looks | configuration | " + " | ".join(k.replace("_", " ") for k in keys) + " |",
             "|---|---|" + "---|" * len(keys)]
    for name, figures in slices.items():
        for k, f in figures.items():
            lines.append(f"| {name} | {k} | " + " | ".join(str(f["types"][t]) for t in keys) + " |")
    return "\n".join(lines)


def refusals_table(slices: dict) -> str:
    reasons = sorted({r for figures in slices.values() for f in figures.values() for r in f["refusals"]})
    lines = ["| looks | configuration | " + " | ".join(reasons) + " |", "|---|---|" + "---|" * len(reasons)]
    for name, figures in slices.items():
        for k, f in figures.items():
            lines.append(f"| {name} | {k} | " + " | ".join(str(f["refusals"].get(r, 0)) for r in reasons) + " |")
    return "\n".join(lines)


def report(entries: list[dict], costs: dict, main: dict) -> dict:
    """Every slice's figures: all, natural, injected, each scene, each condition."""
    natural = [e for e in entries if e["condition"] in NATURAL_CONDITIONS]
    slices = {"all": main, "natural": score_slice(natural, costs),
              "injected": score_slice([e for e in entries if e["condition"] in INJECTED], costs)}
    by_scene = {s: score_slice([e for e in entries if e["scene"] == s], costs) for s in SCENES}
    by_scene_natural = {s: score_slice([e for e in natural if e["scene"] == s], costs) for s in SCENES}
    by_condition = {k: score_slice([e for e in entries if e["condition"] == k], costs) for k in CONDITIONS}
    return {"overall": slices, "scene_all": {k: v for k, v in by_scene.items() if v},
            "scene_natural": {k: v for k, v in by_scene_natural.items() if v},
            "condition": {k: v for k, v in by_condition.items() if v}}


def markdown(result: dict) -> str:
    parts = []
    for title, key in (("Overall", "overall"), ("By scene (natural looks)", "scene_natural"),
                       ("By scene (all looks, with the injected ones)", "scene_all"),
                       ("By condition", "condition")):
        parts += [f"### {title}", "", headline_table(result[key]), "", types_table(result[key]), "",
                  "Refusals by reason (every refusal decision):", "", refusals_table(result[key]), ""]
    return "\n".join(parts)


# ---------------------------------------------------------------- main

def git(*args) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cases", type=Path, required=True)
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

    rows = grader.run_jobs(grader.make_jobs(args.cases, args.only, calibrate=True, blurred=not args.no_blur),
                           args.workers)
    for row in rows:
        record_ = row["measurement_calibration"]
        if record_.get("error"):
            raise SystemExit(f"{row['variant']}/{row['case']}: the sim calibration was not applied: "
                             f"{record_['error']}")
    entries = trials(rows, policy, code_sha)
    costs = policy.spec.authority["scoring_costs"]

    out.mkdir(parents=True)
    with DecisionStore.open(out / "decisions.sqlite") as store:
        record(store, entries)
        main_figures = score(store, costs, entries)
        store.export_csv(out / "decisions.csv")
    result = report(entries, costs, main_figures)
    meta = {"code_sha": code_sha, "working_tree_dirty": dirty, "cases_dir": str(args.cases),
            "rules": {"version": policy.rules.version, "sha256": policy.rules.sha256},
            "spec": {"version": policy.spec.version, "sha256": policy.spec.sha256},
            "split": {"version": policy.split.version, "sha256": policy.split.sha256},
            "measurement_calibration": {"version": calibration.version, "file": calibration.file,
                                        "sha256": calibration.sha256},
            "costs": {k: v for k, v in costs.items() if k != "provisional"},
            "looks": len(rows), "cases": len(entries),
            "cases_by_condition": {k: sum(e["condition"] == k for e in entries) for k in CONDITIONS},
            "not_run": NOT_RUN, "store": str(out / "decisions.sqlite"), "csv": str(out / "decisions.csv")}
    (out / "summary.json").write_text(json.dumps({"meta": meta, **result}, indent=1) + "\n")
    (out / "tables.md").write_text(markdown(result))
    print(json.dumps(meta, indent=1))
    print(markdown(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
