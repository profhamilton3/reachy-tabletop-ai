"""S5 (#132, sim #271): the development-only report of the active-look runs, from their summary.json files.

    python scripts/s5_report.py --runs rest=<dir> v0=<dir> v1=<dir> --md out.md --figure out.png [--f rest=<dir>]

Reads results only; renders nothing and calls nothing. Every number is a development number on simulator renders."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

LABEL = {"rest": "arm at rest", "v0": "parked v0", "v1": "parked v1"}


def load(path: str) -> dict:
    return json.loads((Path(path) / "summary.json").read_text())


def pct(x):
    return "n/a" if x is None else f"{100 * x:.1f}%"


def table(runs: dict) -> str:
    out = ["| figure | " + " | ".join(f"{LABEL[k]}" for k in runs) + " |", "|---|" + "---|" * len(runs)]
    data = {}
    for k, path in runs.items():
        s = load(path)
        a = s["active"]
        act = s["all"]["E"] if "E" in s.get("all", {}) else None
        data[k] = {"pas": a["passive"]["E"], "skip": a["skip"]["E"], "act": act, "a": a, "meta": s["meta"]}

    def line(title, fn):
        out.append(f"| {title} | " + " | ".join(str(fn(d)) for d in data.values()) + " |")

    def cov(d):
        return f"{d['committed']} ({pct(d['coverage'])})"

    def err(d):
        return f"{pct(d['selective_error_rate'])} / {d['mean_cost']:.4f}"

    def conv(d):
        v = d["a"]["vs_passive"]
        return f"{v['referrals_converted']} ({v['converted_correct']} / {v['converted_wrong']})"

    def futile(d):
        f = d["a"]["futile"]
        return f"{f['futile_total']} ({f['none_row_looks']}; {f['k4b_looks']}; {f['robot_body']['false_positive']})"

    def per_s(d):
        by = d["a"]["time_per_look"]["by_source"]
        return " / ".join(str(by.get(src, {}).get("mean_s", "n/a")) for src in ("active_plan", "passive_ladder"))

    def per_case_s(d):
        pc = d["a"]["time_per_look"]["per_case"]
        return f"{pc['active']['mean_s']} / {pc['passive']['mean_s']}"

    def looks(d):
        lp = d["a"]["looks_per_case"]
        return f"{lp['active']['mean']} / {lp['passive']['mean']}"

    line("cases", lambda d: d["a"]["vs_passive"]["cases"])
    line("E-passive: committed (coverage)", lambda d: cov(d["pas"]))
    line("E-active: committed (coverage)", lambda d: cov(d["act"]))
    line("E-passive: selective error / mean cost", lambda d: err(d["pas"]))
    line("E-active: selective error / mean cost", lambda d: err(d["act"]))
    line("E-passive: unnecessary referrals", lambda d: d["pas"]["types"]["unnecessary_referral"])
    line("E-active: unnecessary referrals", lambda d: d["act"]["types"]["unnecessary_referral"])
    line("referrals converted (correct / wrong)", conv)
    line("wrong decisions added (acceptance 0)", lambda d: d["a"]["vs_passive"]["wrong_decisions_added"])
    line("committed cases lost", lambda d: d["a"]["vs_passive"]["committed_lost"])
    line("skip counterfactual: committed / selective error / mean cost",
         lambda d: f"{d['skip']['committed']} / {pct(d['skip']['selective_error_rate'])} "
                   f"/ {d['skip']['mean_cost']:.4f}")
    line("looks per case, active / passive (mean)", looks)
    line("looks per case, active (histogram)", lambda d: d["a"]["looks_per_case"]["active"]["histogram"])
    line("futile looks (none rows; K4b looks; robot_body false positives)", futile)
    line("modelled s per look: active plan / passive ladder", per_s)
    line("modelled s per case, active / passive", per_case_s)
    line("A (first look only) commits, of cases",
         lambda d: f"A committed {d['a']['passive']['A']['committed']} of {d['a']['passive']['A']['cases']}")
    return "\n".join(out) + "\n"


def figure(runs: dict, path: str) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(6.4, 4.4))
    colors = {"rest": "#1b6ca8", "v0": "#d98324", "v1": "#7a7a7a"}
    for k, p in runs.items():
        s = load(p)
        pas, act = s["active"]["passive"]["E"], s["all"]["E"]
        lp = s["active"]["looks_per_case"]
        series = (("passive", pas, "o", lp["passive"]["mean"]), ("active", act, "s", lp["active"]["mean"]))
        for who, d, mark, n_looks in series:
            err = d["selective_error_rate"]
            ax.scatter(d["coverage"], 0 if err is None else err, marker=mark, color=colors[k], s=60,
                       facecolors="none" if who == "passive" else colors[k],
                       label=f"{LABEL[k]}, E-{who} ({n_looks} looks/case)")
    ax.set_xlabel("coverage (share of 1,176 development cases committed)")
    ax.set_ylabel("selective error rate (committed wrongly)")
    ax.set_ylim(-0.02, 0.1)
    ax.set_title("Risk-coverage, E-passive vs E-active (DEVELOPMENT ONLY, sim c46f4e4)", fontsize=9)
    ax.legend(fontsize=7, loc="center right")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=160)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", nargs="+", required=True, help="rest=<dir> v0=<dir> v1=<dir>")
    ap.add_argument("--md")
    ap.add_argument("--figure")
    args = ap.parse_args()
    runs = dict(r.split("=", 1) for r in args.runs)
    text = table(runs)
    print(text)
    if args.md:
        Path(args.md).write_text(text)
    if args.figure:
        figure(runs, args.figure)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
