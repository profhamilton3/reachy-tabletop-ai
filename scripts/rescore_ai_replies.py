"""Re-score a run's stored AI decisions under today's reply checks (#83), with no call.

    python scripts/rescore_ai_replies.py <run dir>      # reads <run dir>/decisions.sqlite, writes rescored.json

Each C, D and F decision that kept the model's reply is checked again with reasoner.ai.rescore(): the decision
decide() now makes from that same reply (owner, 2026-11-30: a rationale of fewer than 5 words, or an answer that
contradicts the request, is reasoner_invalid). The store is opened read-only and keeps every decision as it was
made; rescored.json lists the decisions whose outcome changes, before and after. Offline: no network, no motion.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from reachy_ai.reasoner import ai  # noqa: E402
from reachy_ai.reasoner import contract as c  # noqa: E402


def label(decision: c.Decision) -> str:
    if decision.refusal is not None:
        return f"refusal:{decision.refusal}"
    return decision.disposition + (f":{decision.remeasure_route}" if decision.remeasure_route else "")


def rescore_store(store: Path) -> dict:
    with sqlite3.connect(f"file:{store}?mode=ro", uri=True) as conn:
        rows = conn.execute("SELECT d.decision_id, r.case_id, r.request_json, d.decision_json FROM decisions d "
                            "JOIN requests r USING (request_id) WHERE d.configuration IN (%s) ORDER BY d.decision_id"
                            % ", ".join("?" * len(ai.AI_CONFIGURATIONS)), ai.AI_CONFIGURATIONS).fetchall()
    changed, with_reply = [], 0
    for decision_id, case_id, request_json, decision_json in rows:
        request = c.Request.from_dict(json.loads(request_json))
        before = c.Decision.from_dict(json.loads(decision_json))
        with_reply += any(r.rule_id == ai.RAW_REPLY_RULE_ID for r in before.reasons)
        after = ai.rescore(before, request)
        if after != before:
            changed.append({"decision_id": decision_id, "case_id": case_id, "configuration": before.configuration,
                            "reobservation_count": request.reobservation_count, "before": label(before),
                            "after": label(after), "why": after.reasons[0].text})
    return {"store": str(store), "checks": {"min_rationale_words": ai.MIN_RATIONALE_WORDS,
                                            "contradiction": "cell_not_ready while health.cell_ready"},
            "ai_decisions": len(rows), "with_a_reply": with_reply, "changed": changed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("run", type=Path, help="a run directory of scripts/run_dev_trials.py (with decisions.sqlite)")
    args = ap.parse_args(argv)
    store = args.run / "decisions.sqlite"
    if not store.exists():
        raise SystemExit(f"{store} does not exist")
    result = rescore_store(store)
    (args.run / "rescored.json").write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
