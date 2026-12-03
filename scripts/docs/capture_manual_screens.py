#!/usr/bin/env python3
"""Docs only: capture the numbered screenshots and draw the wireframes for docs/USER_MANUAL_VIEWER.md.

Not a runtime dependency: Playwright is pinned in docs/requirements-docs.txt. This script changes no product code.

What it does
  * opens the running viewer (default http://localhost:8081, sim mode), walks to each page state the manual describes,
    overlays numbered badges on the widgets with injected CSS/JS (no image library), and saves PNGs to
    docs/manual_images/viewer/;
  * draws the states that cannot be reached in the simulator (the AI on, a robot-only state, a state that needs a
    live head move) as labelled SVG wireframes (.svg beside a .png render) and says "WIREFRAME" on each.

What it never does
  * It starts nothing: start the viewer yourself (./StereoLauncher.sh). Start it with DECISION_STORE_PATH pointing at
    a scratch file so the example decisions stay out of the real decision store.
  * It presses no motion control. Every click goes through click(), which allows only the ids in SAFE_CLICKS (capture
    a pair, analyze, measure, return to live, open a panel, Decide). It never ticks a confirm box, never presses a
    Move/Set/Capture step button, Stop/Release head or gripper, or the T3 capture buttons.
  * It never turns the AI on: the decisions use configurations A, B and E only (no network, no cost).

Usage
  python scripts/docs/capture_manual_screens.py [--viewer URL] [--out DIR] [--only NAME ...] [--headed]
"""
from __future__ import annotations

import argparse
import html
import sys
import time
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

REPO = Path(__file__).resolve().parents[2]
DEFAULT_OUT = REPO / "docs" / "manual_images" / "viewer"

#: The only controls this script may click. A test of the script's own rules, not of the viewer.
SAFE_CLICKS = {"#capture", "#analyze", "#depth-button", "#resume", "#t3-toggle", "#dp-toggle", "#dp-decide",
               "#dp-body details summary"}
#: The only procedures it may choose (choosing one runs the read-only health check and starts an empty run).
SAFE_PROCEDURES = {"", "zoom_fov", "part_presentation"}

BADGE_CSS = """
.mbadge{position:absolute;z-index:99999;min-width:22px;height:22px;border-radius:11px;background:#e53935;color:#fff;
 font:700 13px/22px system-ui,sans-serif;text-align:center;padding:0 5px;box-shadow:0 0 0 2px #fff;pointer-events:none}
.mframe{position:absolute;z-index:99998;border:2px dashed #e53935;border-radius:4px;pointer-events:none}
"""

BADGE_JS = """
(items) => {
  const missing = [];
  if (!document.getElementById('mbadge-style')) {
    const s = document.createElement('style'); s.id = 'mbadge-style'; s.textContent = %s; document.head.append(s);
  }
  for (const [selector, label, where] of items) {
    const el = document.querySelector(selector);
    if (!el || !el.getClientRects().length) { missing.push(selector); continue; }
    const r = el.getBoundingClientRect();
    const x = r.left + window.scrollX, y = r.top + window.scrollY;
    const frame = document.createElement('div'); frame.className = 'mframe';
    Object.assign(frame.style, {left: (x - 3) + 'px', top: (y - 3) + 'px', width: (r.width + 6) + 'px', height: (r.height + 6) + 'px'});
    const b = document.createElement('div'); b.className = 'mbadge'; b.textContent = label;
    b.style.left = (where === 'right' ? x + r.width - 8 : x - 14) + 'px'; b.style.top = (y - 14) + 'px';
    document.body.append(frame, b);
  }
  return missing;
}
""" % repr(BADGE_CSS)

UNION_JS = """
(selectors) => {
  let box = null;
  for (const s of selectors) {
    const el = document.querySelector(s);
    if (!el || !el.getClientRects().length) continue;
    const r = el.getBoundingClientRect();
    const b = {l: r.left + scrollX, t: r.top + scrollY, r: r.right + scrollX, b: r.bottom + scrollY};
    box = box ? {l: Math.min(box.l, b.l), t: Math.min(box.t, b.t), r: Math.max(box.r, b.r), b: Math.max(box.b, b.b)} : b;
  }
  return box;
}
"""


def click(page: Page, selector: str) -> None:
    assert selector in SAFE_CLICKS, f"refusing to click {selector!r}: not in SAFE_CLICKS"
    page.click(selector)


def choose_procedure(page: Page, value: str) -> None:
    assert value in SAFE_PROCEDURES, f"refusing to choose procedure {value!r}"
    page.select_option("#capture-select", value)


def badges(page: Page, items: list[tuple]) -> None:
    missing = page.evaluate(BADGE_JS, [list(i) + ["left"] * (3 - len(i)) for i in items])
    if missing:
        print("  (not visible, no badge):", ", ".join(missing))


def clear_badges(page: Page) -> None:
    page.evaluate("() => document.querySelectorAll('.mbadge,.mframe').forEach(e => e.remove())")


def shot(page: Page, out: Path, name: str, selectors: list[str], pad: int = 14) -> None:
    box = page.evaluate(UNION_JS, selectors)
    if box is None:
        print(f"  SKIPPED {name}: nothing visible among {selectors}")
        return
    clip = {"x": max(box["l"] - pad, 0), "y": max(box["t"] - pad - 6, 0),
            "width": box["r"] - box["l"] + 2 * pad, "height": box["b"] - box["t"] + 2 * pad + 6}
    page.screenshot(path=str(out / name), clip=clip, full_page=True)
    print("  wrote", name)


def number_result_lines(page: Page) -> None:
    """Number the lines of the decision result card by meaning (1 headline, 2 decision, 3 cell, 4 reasons, 5 policy,
    6 model, 7 code and the reminder), so the figure matches the manual's list."""
    page.evaluate("""() => {
      const box = document.getElementById('dp-result');
      box.dataset.orig = box.dataset.orig || box.textContent;
      const lines = box.dataset.orig.split('\\n').filter(Boolean);
      let seenCode = false;
      box.replaceChildren(...lines.map((text, i) => {
        let n = 4;
        if (i === 0) n = 1; else if (text.startsWith('Decision ')) n = 2; else if (text.startsWith('Cell ready')) n = 3;
        else if (text.startsWith('Policy:')) n = 5; else if (text.startsWith('Model:') || text.startsWith('No AI model')) n = 6;
        else if (text.startsWith('Code:')) { n = 7; seenCode = true; } else if (seenCode) n = 7;
        const row = document.createElement('div');
        const b = document.createElement('span'); b.className = 'mbadge'; b.textContent = n;
        Object.assign(b.style, {position: 'static', display: 'inline-block', marginRight: '8px', verticalAlign: 'middle'});
        row.append(b, document.createTextNode(text)); return row; }));
    }""")


# ------------------------------------------------------------------------------------------------ the page states

def wait_live(page: Page) -> None:
    page.wait_for_function("document.getElementById('source').textContent !== 'CONNECTING'", timeout=20000)
    try:
        page.wait_for_function("document.getElementById('left-state').textContent === 'Live'", timeout=20000)
    except Exception:  # the pictures are still useful if the eyes are not live
        print("  (the cameras are not live; the figure shows what the page shows)")
    time.sleep(1.5)


def fig_overview(page: Page, out: Path) -> None:
    badges(page, [("#source", 1), ("header .badges span:nth-child(2)", 2), ("header .badges span:nth-child(3)", 3),
                  ("#left-state", 4), ("#right-state", 5), ("#left-image", 6), ("#left-metrics", 7),
                  ("#view-mode", 8), ("#capture", 9), ("#notice", 10)])
    shot(page, out, "01_overview.png", ["header", ".toolbar", "#notice"])
    clear_badges(page)


def fig_captured_pair(page: Page, out: Path) -> None:
    if page.is_disabled("#capture"):
        print("  SKIPPED 02_captured_pair: Capture pair is disabled (the cameras cannot capture)")
        return
    click(page, "#capture")
    page.wait_for_function("document.getElementById('view-mode').textContent === 'Captured pair'", timeout=15000)
    if not page.is_disabled("#analyze"):
        click(page, "#analyze")
        try:
            page.wait_for_function("!document.getElementById('toggle-overlay').hidden || "
                                   "document.getElementById('analysis-summary').textContent.length > 0", timeout=20000)
        except Exception:
            pass
        if not page.is_hidden("#depth-button") and not page.is_disabled("#depth-button"):
            click(page, "#depth-button")
            try:
                page.wait_for_function("!document.getElementById('depth-content').hidden", timeout=20000)
            except Exception:
                pass
    time.sleep(1)
    badges(page, [("#left-state", 1), ("#pair-info", 2), ("#notice", 3), ("#resume", 4), ("#analyze", 5),
                  ("#metadata", 6), ("#save-zip", 7), ("#toggle-overlay", 8), ("#depth-button", 9)])
    shot(page, out, "02_captured_pair.png", ["header", ".toolbar", "#notice", "#analysis-panel", "#depth-panel"])
    clear_badges(page)
    click(page, "#resume")


def fig_data_capture(page: Page, out: Path) -> None:
    choose_procedure(page, "zoom_fov")
    page.wait_for_function("!document.getElementById('capture-body').hidden || "
                           "document.getElementById('capture-note').textContent.length > 0", timeout=60000)
    time.sleep(1)
    badges(page, [("#capture-select", 1), ("#head-stop", 2), ("#confirm-release", 3), ("#head-release", 4),
                  ("#head-mode", 5), ("#gripper-stop", 6), ("#gripper-mode", 7), ("#capture-summary", 8),
                  ("#capture-instructions", 9), ("#capture-steps li:first-child", 10), ("#run-download", 11),
                  ("#run-discard", 12), ("#capture-note", 13)])
    shot(page, out, "03_data_capture.png", ["#capture-panel"])
    clear_badges(page)
    choose_procedure(page, "part_presentation")
    page.wait_for_function("!document.getElementById('part-box').hidden", timeout=60000)
    time.sleep(1)
    badges(page, [("#part-design", 1), ("#part-spot", 2), ("#part-orientation", 3), ("#part-top", 4),
                  ("#part-label", 5), ("#part-instance", 6), ("#part-note", 7), ("#part-record", 8),
                  ("#part-reference", 9), ("#part-analyze", 10), ("#part-status", 11)])
    shot(page, out, "04_part_box.png", ["#part-box", "#scene-box"])
    clear_badges(page)
    choose_procedure(page, "")
    time.sleep(0.5)


def fig_t3(page: Page, out: Path) -> None:
    click(page, "#t3-toggle")
    page.wait_for_function("!document.getElementById('t3-body').hidden", timeout=10000)
    time.sleep(1)
    badges(page, [("#t3-toggle", 1), ("#t3-reference", 2), ("#t3-confirm-head", 3), ("#t3-capture-empty", 4),
                  ("#t3-analyze", 5), ("#head-stop-t3", 6), ("#t3-head-mode", 7), ("#t3-notice", 8)])
    shot(page, out, "05_t3_panel.png", ["#t3-panel"])
    clear_badges(page)
    click(page, "#t3-toggle")


def fill_truth(page: Page, kind: str, height, width, hole: str, hole_mm, flags=()) -> None:
    page.select_option("#dp-mode", "sim_truth")
    page.select_option("#dp-kind", kind)
    page.select_option("#dp-orientation", "upright")
    page.fill("#dp-height", "" if height is None else str(height))
    page.fill("#dp-height-bound", "1")
    page.fill("#dp-width", "" if width is None else str(width))
    page.fill("#dp-width-bound", "1")
    page.select_option("#dp-hole", hole)
    page.fill("#dp-hole-mm", "" if hole_mm is None else str(hole_mm))
    page.fill("#dp-hole-bound", "1")
    for box in page.query_selector_all(".dp-degradation"):
        want = box.get_attribute("value") in flags
        if box.is_checked() != want:
            box.set_checked(want)


def decide(page: Page, case_id: str, instance: str, **truth) -> str:
    fill_truth(page, **truth)
    page.fill("#dp-case", case_id)
    page.fill("#dp-instance", instance)
    page.fill("#dp-lot", "DOCS")
    page.select_option("#dp-split", "development")
    page.select_option("#dp-configuration", "E")
    page.wait_for_function("!document.getElementById('dp-decide').disabled", timeout=30000)
    page.evaluate("() => { delete document.getElementById('dp-result').dataset.orig; }")
    click(page, "#dp-decide")
    page.wait_for_function("document.getElementById('dp-notice').textContent !== 'Deciding…' && "
                           "!document.getElementById('dp-decide').disabled", timeout=60000)
    notice = page.inner_text("#dp-notice")
    if not notice.startswith("Recorded"):
        raise RuntimeError(f"the decision was refused: {notice}")
    return page.inner_text("#dp-result")


def fig_decision(page: Page, out: Path) -> None:
    click(page, "#dp-toggle")
    page.wait_for_function("document.getElementById('dp-configuration').options.length > 0", timeout=15000)
    time.sleep(1)
    badges(page, [("#dp-toggle", 1), ("#dp-ai-note", 2), ("#dp-learning", 3), ("#dp-report", 4), ("#dp-awaiting", 5),
                  ("#dp-configuration", 6), ("#dp-split", 7), ("#dp-instance", 8), ("#dp-lot", 9),
                  ("#dp-expected", 10), ("#dp-case", 11), ("#dp-mode", 12), ("#dp-pair-note", 13),
                  ("#dp-decide", 14), ("#dp-again", 15), ("#dp-notice", 16)])
    shot(page, out, "06_decision_panel.png", ["#dp-panel"])
    clear_badges(page)

    page.select_option("#dp-mode", "sim_truth")
    page.check("#dp-twin")
    time.sleep(0.5)
    badges(page, [("#dp-kind", 1), ("#dp-orientation", 2), ("#dp-height", 3), ("#dp-height-bound", 4),
                  ("#dp-width", 5), ("#dp-width-bound", 6), ("#dp-hole", 7), ("#dp-hole-mm", 8),
                  ("#dp-hole-bound", 9), ("#dp-degradations", 10), ("#dp-twin", 11)])
    shot(page, out, "07_decision_sim_truth.png", ["#dp-truth", "#dp-mode"])
    clear_badges(page)
    page.uncheck("#dp-twin")

    results = {}
    # PART221-like: a tall cylinder with a hole -> accept
    results["09_result_accept.png"] = ("doc-accept", "PART221-A", dict(kind="cylinder", height=69.85, width=49.2, hole="present", hole_mm=25.4))
    results["10_result_reject.png"] = ("doc-reject", "PART211-A", dict(kind="cylinder", height=25.4, width=49.2, hole="present", hole_mm=25.4))
    results["11_result_rework.png"] = ("doc-rework", "PART220-A", dict(kind="cylinder", height=69.85, width=49.2, hole="absent", hole_mm=None))
    results["12_result_remeasure_reobserve.png"] = ("doc-reobserve", "PART221-B", dict(kind="cylinder", height=69.85, width=49.2, hole="present", hole_mm=25.4, flags=("blurred",)))
    for name, (case, instance, truth) in results.items():
        text = decide(page, case, instance, **truth)
        print("  ", name, "->", text.splitlines()[0])
        number_result_lines(page)
        if name == "09_result_accept.png":
            page.evaluate("() => {const d = document.querySelector('#dp-body details'); if (d) d.open = true;}")
            badges(page, [("#dp-adjudication-title", 8), ("#dp-adjudication-form [name=answer]", 9),
                          ("#dp-adjudication-form [name=operator_rating]", 10),
                          ("#dp-adjudication-form [name=adjudicator]", 11),
                          ("#dp-adjudication-form button[type=submit]", 12), ("#dp-body details summary", 13)])
            shot(page, out, "08_result_and_adjudication.png", ["#dp-result", "#dp-adjudication", "#dp-body details"])
            clear_badges(page)
            page.evaluate("() => {const d = document.querySelector('#dp-body details'); if (d) d.open = false;}")
        shot(page, out, name, ["#dp-result"], pad=10)
    # the third look at one case: referral
    for i in range(3):
        text = decide(page, "doc-refer", "PART221-C", kind="cylinder", height=69.85, width=49.2, hole="present", hole_mm=25.4, flags=("blurred",))
        print("   doc-refer look", i + 1, "->", text.splitlines()[0])
    number_result_lines(page)
    shot(page, out, "13_result_remeasure_refer.png", ["#dp-result"], pad=10)
    text = decide(page, "doc-spec-unknown", "PARTX-A", kind="cylinder", height=150, width=49.2, hole="present", hole_mm=25.4)
    print("   doc-spec-unknown ->", text.splitlines()[0])
    number_result_lines(page)
    shot(page, out, "14_result_refusal_spec_unknown.png", ["#dp-result"], pad=10)


# ------------------------------------------------------------------------------------------------ wireframes

W, H = 980, 560
FONT = "ui-monospace, Menlo, Consolas, monospace"


def svg_open(title: str, h: int = H) -> list[str]:
    return [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h}" viewBox="0 0 {W} {h}" font-family="{FONT}">',
            f'<rect width="{W}" height="{h}" fill="#1a1a2e"/>',
            f'<rect x="0" y="0" width="{W}" height="30" fill="#ffb74d"/>',
            f'<text x="12" y="20" font-size="14" font-weight="700" fill="#1a1a2e">WIREFRAME — not a capture · {html.escape(title)}</text>']


def box(x, y, w, h, label="", fill="#16213e", stroke="#2b3a63", color="#e0e0e0", size=12, dash=False, bold=False):
    d = ' stroke-dasharray="5 4"' if dash else ""
    out = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="5" fill="{fill}" stroke="{stroke}"{d}/>']
    for i, line in enumerate(label.split("\n") if label else []):
        out.append(f'<text x="{x + 10}" y="{y + 18 + i * (size + 5)}" font-size="{size}" fill="{color}"'
                   f'{" font-weight=\"700\"" if bold else ""}>{html.escape(line)}</text>')
    return out


def bdg(x, y, n):  # n is a number or a letter
    return [f'<circle cx="{x}" cy="{y}" r="11" fill="#e53935" stroke="#fff" stroke-width="2"/>',
            f'<text x="{x}" y="{y + 4.5}" font-size="12" font-weight="700" fill="#fff" text-anchor="middle">{n}</text>']


def wf_ai_on() -> list[str]:
    s = svg_open("Decision panel with the AI on (REACHY_AI_REASONER=1 and ANTHROPIC_API_KEY set)")
    s += box(20, 46, 940, 56, "One API call per observation and configuration, at most 3 per case (the first look and 2\nre-observations). Model: claude-opus-5-5. A decision is a proposal. Nothing here moves the robot…", "#101d32")
    s += bdg(14, 52, 'A')
    s += box(20, 114, 300, 30, "Configuration  ▾", "#101d32", "#43638a")
    s += bdg(14, 118, 'B')
    items = ["A: fixed rule table", "B: A with re-observation", "E: deterministic, uncertainty-aware",
             "C: AI with the rules in prose (prompt_v2)", "D: AI with the twin's feasibility",
             "F: D with E as a refusal-only veto"]
    for i, t in enumerate(items):
        s += box(20, 146 + i * 28, 300, 26, t, "#0f3460", "#43638a", "#e0e0e0")
    s += box(340, 146, 270, 168, "All six are enabled.\nWith the AI off, C, D and F read\n'(AI off)' and are disabled.\nC0 is not in the list.\n\nA  the AI note: model and call limit\nB  the Configuration list\nC  this note\n1-7  the result card lines", "#1a1a2e", "#43638a", "#9aa6c1", dash=True)
    s += bdg(334, 150, 'C')
    s += box(20, 330, 940, 190, "", "#102d38", "#478f86")
    lines = ["DISPOSITION: accept → left_tray",
             "Decision 42 · configuration C · case doc-ai (development) · re-observations before: 0 · input perceived",
             "Cell ready: yes",
             "AI: The AI reasoner answered accept (confidence 0.86).",
             "Policy: spec_v2 … · rules_v3 … · prompt_v2 … · split_v0 …",
             "Model: claude-opus-5-5 · confidence 0.86 · raw reply kept in the store",
             "Code: <12 hex>   A decision is a proposal. Nothing here moves the robot; a person carries it out."]
    for i, t in enumerate(lines):
        s += [f'<text x="52" y="{356 + i * 22}" font-size="12" fill="#e0e0e0">{html.escape(t)}</text>']
        s += bdg(32, 352 + i * 22, [1, 2, 3, 4, 5, 6, 7][i])
    s.append("</svg>")
    return s


def wf_referral() -> list[str]:
    s = svg_open("The referral after an API refusal (HTTP 400)", 330)
    s += box(20, 46, 940, 220, "", "#3a1d1d", "#ef5350")
    lines = ["REFUSAL: reasoner_invalid → none",
             "Decision 43 · configuration C · case doc-ai-2 (development) · re-observations before: 0 · input perceived",
             "Cell ready: yes",
             "AI: The AI reasoner gave no reply (BadRequestError 400). Refer.",
             "Policy: spec_v2 … · rules_v3 … · prompt_v2 … · split_v0 …",
             "Model: claude-opus-5-5 · confidence none",
             "Code: <12 hex>   A decision is a proposal. Nothing here moves the robot; a person carries it out."]
    for i, t in enumerate(lines):
        s += [f'<text x="52" y="{72 + i * 24}" font-size="12" fill="#e0e0e0">{html.escape(t)}</text>']
        s += bdg(32, 68 + i * 24, [1, 2, 3, 4, 5, 6, 7][i])
    s += box(20, 276, 940, 40, "Recorded (counts toward the 3-call cap), not retried, no disposition guessed. A person measures the part.", "#1a1a2e", "#43638a", "#ffb74d", dash=True)
    s.append("</svg>")
    return s


def wf_t3_boards() -> list[str]:
    s = svg_open("T3-Analysis boards after Analyze board (needs a live head move to board_view)", 440)
    for title, x0 in (("1  Reachy's view", 40), ("2  The player's view", 380)):
        s += [f'<text x="{x0}" y="62" font-size="12" fill="#9aa6c1">{title}</text>']
        cells = ["X", "·", "O", "·", "X", "?", "O", "·", "·"]
        for i, c in enumerate(cells):
            cx, cy = x0 + (i % 3) * 92, 72 + (i // 3) * 92
            color = {"X": "#64b5f6", "O": "#ffb74d", "·": "#4a5675", "?": "#fff176"}[c]
            s += box(cx, cy, 88, 88, "", "#101d32", "#fff176" if c == "?" else "#2b3a63", dash=(c == "?"))
            s += [f'<text x="{cx + 6}" y="{cy + 14}" font-size="10" fill="#7d8aa8">r{i // 3 + 1}c{i % 3 + 1}</text>',
                  f'<text x="{cx + 44}" y="{cy + 58}" font-size="38" fill="{color}" text-anchor="middle">{c}</text>']
            if c == "?":
                s += [f'<text x="{cx + 70}" y="{cy + 80}" font-size="20" fill="#fff176" opacity=".4">O</text>']
    s += bdg(236, 176, 3)
    s += box(40, 360, 150, 30, "Accept suggestions", "#0f3460", "#43638a") + bdg(34, 364, 4)
    s += box(210, 360, 230, 30, "Confirm board (disabled)", "#0f3460", "#43638a", "#7d8aa8") + bdg(204, 364, 5)
    s += box(700, 72, 260, 150, "3  a '?' square: the faint letter\n   is a suggestion, not an answer\n4  fills every '?' from the\n   suggestions\n5  enabled only when no '?' is\n   left", "#1a1a2e", "#43638a", "#9aa6c1", dash=True)
    s += box(40, 402, 640, 28, "Click a square to cycle X, O, empty, other (#).   ✎ marks a square you changed.", "#16213e", "#2b3a63", "#9aa6c1")
    s.append("</svg>")
    return s


def wf_robot_header() -> list[str]:
    s = svg_open("Robot mode: the header, and a Sound check run whose health check failed", 340)
    s += box(20, 46, 940, 46, "Reachy 1.2 — Stereo View                                            [ROBOT] [READ ONLY] [RECORDING OFF]", "#16213e")
    s += bdg(836, 52, 1)
    s += box(20, 104, 460, 150, "LEFT CAMERA                                  Live\n(the robot's left eye, from the SDK)\n\n640 × 480 · 15 fps · observed age 61 ms", "#16213e")
    s += box(500, 104, 460, 150, "RIGHT CAMERA                                 Live\n(the robot's right eye)\n\n640 × 480 · 15 fps · observed age 58 ms", "#16213e")
    s += box(20, 266, 940, 56, "Sound check v1 · Reachy's speaker and microphones … · zoom commands: live · head motion: live · gripper motion: live\n · health check FAILED (recorded, not refused): clock_offset", "#16213e", "#ffb74d", "#ffb74d")
    s += bdg(14, 270, 2)
    s.append("</svg>")
    return s


WIREFRAMES = {"15_wireframe_ai_on": (wf_ai_on, H), "16_wireframe_referral_400": (wf_referral, 330),
              "17_wireframe_t3_boards": (wf_t3_boards, 440), "18_wireframe_robot_header": (wf_robot_header, 340)}


def draw_wireframes(page: Page, out: Path, only: set[str]) -> None:
    for name, (build, _height) in WIREFRAMES.items():
        if only and name not in only:
            continue
        svg = "\n".join(build())
        (out / f"{name}.svg").write_text(svg, encoding="utf-8")
        page.set_content(f'<html><body style="margin:0;background:#1a1a2e">{svg}</body></html>')
        page.locator("svg").screenshot(path=str(out / f"{name}.png"))
        print("  wrote", f"{name}.svg", "and .png")


# ------------------------------------------------------------------------------------------------ main

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--viewer", default="http://localhost:8081")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--only", nargs="*", default=[], help="figure groups: overview pair capture t3 decision wireframes")
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    want = set(args.only)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        page = browser.new_page(viewport={"width": 1320, "height": 1000}, device_scale_factor=1.5)
        try:
            if not want or want & {"overview", "pair", "capture", "t3", "decision"}:
                page.goto(args.viewer)
                wait_live(page)
                steps = [("overview", fig_overview), ("pair", fig_captured_pair), ("capture", fig_data_capture),
                         ("t3", fig_t3), ("decision", fig_decision)]
                for key, fn in steps:
                    if not want or key in want:
                        print(key)
                        fn(page, args.out)
            if not want or "wireframes" in want:
                print("wireframes")
                draw_wireframes(page, args.out, set())
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
