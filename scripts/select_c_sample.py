"""Choose a stratified sample of development cases for configuration C (#80, owner 2026-11-30), from a run of
scripts/run_dev_trials.py that decided every development case with E: its looks.json (each case's condition) and its
DecisionStore (each case's first-look request and E's decisions). E is deterministic, so the run's E decisions are
the ones a new run at the same code makes.

    python scripts/select_c_sample.py <run dir> --per-stratum 25 --seed 20261130 --out <selection.json>

The strata, judged on each case's FIRST look and E's FINAL decision:
- pool_measured:        a pool piece (not a spec part), the first look measured something;
- not_ready_measured:   injected_cell_not_ready, the first look measured something (so C asks the model);
- stale:                injected_stale_observation;
- natural_e_commits:    a natural look (clear, blurred, occluded, lying) on which E commits (accept, reject, rework).
"Measured something": a height, width, hole state or orientation (reasoner.ai's no-measurement rule). Each stratum's
cases are sampled with random.Random(seed + stratum index) from its sorted case ids. A held-out case cannot be chosen
(the run holds development cases only, and scripts/run_dev_trials.py refuses a held-out look). Read-only, offline.
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from reachy_ai.reasoner import ai  # noqa: E402
from reachy_ai.reasoner import contract as c  # noqa: E402

NATURAL = ("clear", "blurred", "occluded", "lying")
COMMITTING = ("accept", "reject", "rework")
STRATA = ("pool_measured", "not_ready_measured", "stale", "natural_e_commits")


def measured(request: c.Request) -> bool:
    return not ai._nothing_measured(request.observation)


def stratum_of(condition: str, first: c.Request, e_final: c.Decision) -> str | None:
    if condition == "non_spec" and measured(first):
        return "pool_measured"
    if condition == "injected_cell_not_ready" and measured(first):
        return "not_ready_measured"
    if condition == "injected_stale_observation":
        return "stale"
    if condition in NATURAL and e_final.disposition in COMMITTING:
        return "natural_e_commits"
    return None


def pools(run: Path) -> dict[str, list[str]]:
    conditions = {e["case_id"]: e["condition"] for e in json.loads((run / "looks.json").read_text())}
    first, e_final = {}, {}
    with sqlite3.connect(f"file:{run / 'decisions.sqlite'}?mode=ro", uri=True) as conn:
        for case_id, split, count, request_json, decision_json in conn.execute(
                "SELECT r.case_id, r.split, r.reobservation_count, r.request_json, d.decision_json FROM decisions d "
                "JOIN requests r USING (request_id) WHERE d.configuration = 'E' ORDER BY d.decision_id"):
            if split != "development":
                raise SystemExit(f"{case_id} is {split}: only development cases may be chosen")
            if count == 0:
                first[case_id] = c.Request.from_dict(json.loads(request_json))
            e_final[case_id] = c.Decision.from_dict(json.loads(decision_json))
    out: dict[str, list[str]] = {s: [] for s in STRATA}
    for case_id, condition in conditions.items():
        stratum = stratum_of(condition, first[case_id], e_final[case_id])
        if stratum is not None:
            out[stratum].append(case_id)
    return {s: sorted(ids) for s, ids in out.items()}


def select(available: dict[str, list[str]], per_stratum: int, seed: int) -> dict[str, list[str]]:
    chosen = {}
    for index, stratum in enumerate(STRATA):
        ids = available[stratum]
        if len(ids) < per_stratum:
            raise SystemExit(f"{stratum}: {len(ids)} cases, fewer than {per_stratum}")
        chosen[stratum] = sorted(random.Random(seed + index).sample(ids, per_stratum))
    return chosen


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--per-stratum", type=int, required=True)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    available = pools(args.run)
    chosen = select(available, args.per_stratum, args.seed)
    result = {"seed": args.seed, "per_stratum": args.per_stratum, "source_run": str(args.run),
              "strata": list(STRATA), "available": {s: len(v) for s, v in available.items()},
              "case_ids": chosen, "all_case_ids": sorted(x for v in chosen.values() for x in v)}
    args.out.write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k not in ("case_ids", "all_case_ids")}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
