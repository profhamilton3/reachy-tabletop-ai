"""Offline analysers for a returned data-capture bundle (#28). No robot, no network.

    python scripts/analyze_capture_bundle.py reachy-capture-zoom_fov.zip
    python scripts/analyze_capture_bundle.py reachy-capture-depth_ruler.zip [--calibration PATH] [--json OUT.json]
    python scripts/analyze_capture_bundle.py reachy-capture-head_sweep.zip [--calibration PATH]
    python scripts/analyze_capture_bundle.py reachy-capture-sound_check.zip
    python scripts/analyze_capture_bundle.py reachy-capture-robot_inventory.zip
    python scripts/analyze_capture_bundle.py reachy-capture-gripper_range.zip
    python scripts/analyze_capture_bundle.py reachy-capture-focus_check.zip
    python scripts/analyze_capture_bundle.py reachy-capture-part_presentation.zip --reference EMPTY.zip

The bundle comes from the stereo viewer's "Data capture" dropdown (or the CLI fallbacks) and is checked
against its SHA-256 manifest first. Which analyser runs follows the procedure kind:

  zoom   apparent taped-cell pitch in px per zoom level (raw frames, the cell finder of zoom_fov_check.py),
         and the ratio to the widest level. The level is the cameras' read-back, never the request: a
         missing read-back or mixed levels within a step is a finding.
  depth  stereo forward depth against the ruler per distance (the viewer's own SGBM path, as in
         ruler_depth_test.py), reported against the flat 15 mm target AND the analytic sensitivity
         dZ = Z^2 / (f B) per pixel of disparity error from docs/PERCEPTION_STAGE1.md, so the 1.2 m
         result is judged at what a pixel of disparity is worth there. f (rectified, px) and B come
         from the calibration profile; --focal-px / --baseline-m override them.
  head   (head sweep, board-view approach) the taped grid found in both eyes, its centre triangulated
         with the profile and carried into the torso frame with the RECORDED neck angles
         (stereo_depth.camera_to_torso, the URDF head transform). The spread of that centre across head
         poses is the consistency of the head/neck calibration: the board does not move.
  sound  (Sound check, #59) per channel: RMS and peak in dBFS for the loopback recording (the tone playing)
         and the room baseline, the loopback-minus-baseline margin, the channel count found against the
         helper's channel layout (4 plain; the ReSpeaker's respeaker6: ch0 processed, ch1-4 the microphones,
         ch5 the playback reference, which should carry the tone; respeaker1: one processed channel), and a
         dead or clipped channel flag; plus the operator's heard / not heard answers.
  inventory (Robot inventory, #62) the open questions answered from the SDK reads and the NUC probes: #7 is
         the ReSpeaker there, with how many channels (6: the 6-channel firmware, 1: the 1-channel one); #59 the
         playback devices and the helper's --play-device; #6 the IMU topic, its message type and one sample's
         fields; the system versions; the SDK version, joint count and every read error.
  gripper (Gripper range, #27 Part A; docs/gripper-capture-format.md, format_version 1) the range the gripper
         moved over in the empty sweep, where the open and shut ends were (the position stopped following), whether
         -68 deg (the sim's validated release) was reached, where the SDK's gripper.open() / close() go (or why
         that was skipped), the force sensor's Stage 0 zero and its drift over the run, the peak load and
         temperature, and every abort. A format_version it does not know is reported, not read.
  focus  (Focus check, #77) per eye: the starting zoom level and raw zoom and focus, the sharpness on the board
         before and after (variance of the Laplacian and Canny edge density, measured again here on the bundle's
         own pairs), the sweep's curve, its peak and the value applied, 'no focus effect' on a flat curve (the
         simulator), the exact restore, and the comparison with Pollen's autofocus. The inventory analyser also
         reports whether the camera service homes and autofocuses at boot and whether a focus node runs; the zoom
         analyser reports the refocus at each level and the exact lens restore of a v5 run.
  part   (Part presentation, #84; needs --reference, a run of the same procedure with the board EMPTY) the observation
         block of disposition_decision.v1: kind, height, width, top-face hole, orientation, sufficiency flags and the
         observed colour, measured by perception/part_perception.py. ground_truth.json is not read.
"""

import argparse
import csv
import io
import json
import math
import re
import statistics
import sys
import wave
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_stereo_calibration as check  # noqa: E402
import derive_stereo_calibration as grid  # noqa: E402
import ruler_depth_test as ruler  # noqa: E402
import zoom_fov_check as zoom_check  # noqa: E402

from reachy_ai.camera_zoom import (  # noqa: E402
    EYES,
    SCENE_ZOOM,
    ZOOM_READBACK,  # noqa: E402
)
from reachy_ai.config import GRIPPER_FOLLOW_TOL_DEG  # noqa: E402
from reachy_ai.pair_bundle import read_bundle  # noqa: E402
from reachy_ai.perception import focus as focus_mod  # noqa: E402
from reachy_ai.perception.procedures import (  # noqa: E402
    INVENTORY_PROBES,
    SENSITIVITY_BASELINE_M,
    SENSITIVITY_FOCAL_PX,
    TOLERANCE_M,
    ZERO_RESTORE_NOTE,
    sensitivity_mm_per_px,
)
from reachy_ai.perception.stereo_depth import DEFAULT_CALIBRATION, PairDepth, camera_to_torso  # noqa: E402

#: Typical sub-pixel limit of block-matching disparity. Not a measured property of this robot: a
#: target that needs less than this per pixel of disparity is tighter than SGBM can promise.
SUBPIXEL_LIMIT_PX = 0.5
#: Pitch ratio to the widest level below which two levels count as the same view.
ZOOM_CHANGE_MIN = 0.03
#: The starting pair matches a tested level when its cell pitch is within this fraction of the level's.
ZOOM_MATCH_TOL = 0.03
#: Head sweep: a board centre further than this from the mean over poses is a finding. #185's camera check
#: (17 views, reachy-1-2-sim docs/reviews/2026-10-14-taught-board-poses-185) spread 6 / 4 / 9 mm in x / y / z.
HEAD_SPREAD_LIMIT_MM = 20.0
#: Head sweep: neck read-backs closer than this (deg) on every joint count as the same pose.
SAME_POSE_DEG = 0.5
#: The board's yaw (#96) uses the far and middle rows alone when they give at least this many corners.
MIN_YAW_CORNERS = 16
#: Sound check: the channel count the loopback should show without a channel layout ("plain").
SOUND_CHANNELS_EXPECTED = 4
#: Why a processed channel's tone margin is reported but not judged.
PROCESSED_NOTE = ("The processed channel's levels are reported, but its tone margin is not judged: the firmware's "
                  "processing (echo cancellation included) can remove Reachy's own tone.")
#: A channel whose RMS stays below this in every recording is dead (an unconnected input reads ~ -inf).
DEAD_DBFS = -80.0
#: Samples within this of full scale count as clipped; a channel with more than CLIP_FRACTION of them is clipped.
CLIP_LEVEL = 32766
CLIP_FRACTION = 0.001
#: The tone must lift a channel's RMS at least this far above the room baseline to count as heard.
MIN_MARGIN_DB = 6.0
#: Robot inventory: how the ReSpeaker USB 4-mic array shows in `arecord -l` and `lsusb` (Seeed, 2886:0018).
RESPEAKER_RE = re.compile(r"respeaker|arrayuac10|2886:0018", re.IGNORECASE)
#: Channel count of the ReSpeaker's capture device -> its firmware (docs/SOUND_CHECK.md §1.1).
RESPEAKER_FIRMWARE = {6: "6-channel firmware (--channel-layout respeaker6)",
                      1: "1-channel firmware (--channel-layout respeaker1)"}


def load(source):
    """(manifest, files, capture) from a bundle path or bytes; raises BadBundle if it was altered."""
    if isinstance(source, (str, Path)):
        source = Path(source).read_bytes()
    manifest, files = read_bundle(source)
    if "capture.json" not in files:
        raise ValueError("not a data-capture bundle (capture.json is missing)")
    return manifest, files, json.loads(files["capture.json"])


def bundle_geometry(capture, files):
    """(source, sim_lens, where) of the cameras that took a bundle: "robot", or "sim" with its lens.

    Read from capture.json; older bundles fall back to the first pair's camera_context.analysis_profile."""
    source, lens, where = capture.get("source"), capture.get("sim_lens"), "capture.json"
    if source is None:
        where = "pair.json analysis_profile"
        for step in capture.get("steps", []):
            for entry in step.get("captures", []):
                raw = files.get(f"{entry['folder']}/pair.json")
                profile = ((json.loads(raw).get("camera_context") or {}).get("analysis_profile") or {}) if raw else {}
                if profile.get("source"):
                    source, lens = profile["source"], profile.get("lens")
                    break
            if source:
                break
    if source is None:
        return "robot", None, "default (bundle does not say)"
    if source == "sim":
        lens = lens if lens in ("distorted", "pinhole") else "distorted"
    return source, (lens if source == "sim" else None), where


def decode_pair(files, folder):
    return tuple(cv2.imdecode(np.frombuffer(files[f"{folder}/{eye}.jpg"], np.uint8), cv2.IMREAD_COLOR)
                 for eye in EYES)


SIM_ZOOM_NOTE = "Field of view from the simulator's zoom model, not the real lens."


def restore_findings(capture):
    """(status line, findings) for the zoom restore step of a v3 zoom run.

    The status line is positive ("zoom restored to IN (read back IN)") only when every eye read back the
    starting level after a live command. Findings: not run, start unknown, failed, or a dry run."""
    restore = [s for s in capture["steps"] if s.get("zoom_role") == "restore"]
    if not restore:
        return None, []  # an older bundle: no start or restore steps
    start, records = capture.get("start_zoom"), restore[0].get("zoom_commands") or []
    last = {r.get("eye"): r for r in records}  # the latest attempt per eye
    if records and all(r.get("mode") == "raw" for r in records):  # v5: the raw zoom and focus, set back exactly
        return raw_restore_findings(last)
    if start is None:
        return None, ["The starting zoom is unknown (not read, unreadable or the eyes differed): the zoom was "
                      "not restored; set it to its starting level by hand."]
    if not records:
        return None, [f"The restore step was not run: the cameras may still be at the last level tested, not "
                      f"the starting level {start}; set the zoom back to {start}."]
    findings = []
    for eye, r in last.items():
        if r.get("dry_run"):
            findings.append(f"Restore to {start} ({eye}) was a dry run: nothing was sent.")
        elif not r.get("ok") or r.get("after") != start:
            why = f" ({r['error']})" if r.get("error") else ""
            action = ZERO_RESTORE_NOTE if start == "ZERO" else f"set the zoom to {start} by hand."
            findings.append(f"Restore FAILED ({eye}): requested {start}, read back {r.get('after')}{why}; {action}")
    status = None
    if not findings and last:
        after = sorted({r["after"] for r in last.values()})
        status = f"zoom restored to {start} (read back {', '.join(after)})"
    return status, findings


def raw_restore_findings(last):
    """(status line, findings) for a v5 restore: every eye's raw zoom and focus read back as at the start."""
    findings = []
    for eye, r in last.items():
        target = r.get("target") or {}
        want = f"zoom {target.get('zoom')}, focus {target.get('focus')}"
        got = r.get("after") or {}
        if r.get("dry_run"):
            findings.append(f"Restore to {want} ({eye}) was a dry run: nothing was sent.")
        elif not r.get("ok") and r.get("level_ok") is False and all(
                got.get(k) == target.get(k) for k in ("zoom", "focus")):
            # #100: the integers are back but the level is not (the simulator keeps the integers stable)
            findings.append(f"Restore FAILED ({eye}): zoom and focus are back ({want}), but the zoom level reads "
                            f"{r.get('level_after')}, not the starting {r.get('target_level')}. {r.get('note') or ''}")
        elif not r.get("ok"):
            findings.append(f"Restore FAILED ({eye}): requested {want}, read back zoom {got.get('zoom')}, focus "
                            f"{got.get('focus')}; set the lens back by hand (zoom_homing() re-references the motors).")
    status = None
    if not findings and last:
        status = ("lens restored exactly: " + "; ".join(
            f"{eye} zoom {(r.get('after') or {}).get('zoom')}, focus {(r.get('after') or {}).get('focus')}"
            + (f", level {r['level_after']}" if r.get("level_after") else "")
            for eye, r in last.items()))
    return status, findings


def refocus_rows(capture):
    """The refocus sweep at each zoom level of a v5 zoom run: one row per level and eye."""
    rows = []
    for step in capture["steps"]:
        for r in step.get("focus_results") or []:
            if r.get("action") == "sweep":
                rows.append({"step": step["label"], "eye": r["eye"], "outcome": r.get("outcome"),
                             "start_focus": r.get("start_focus"), "chosen": r.get("chosen"),
                             "range": r.get("range"), "zoom": r.get("zoom"), "note": r.get("note")})
    return rows


def start_reads(capture):
    """The levels the start step read, in order, one entry per press (eyes joined: 'IN', or 'IN/OUT')."""
    for step in capture["steps"]:
        if step.get("zoom_role") == "start":
            records = step.get("zoom_commands") or []
            return ["/".join(dict.fromkeys(str(r.get("level")) for r in records[n:n + 2]))
                    for n in range(0, len(records), 2)]
    return []


def start_match(capture, files, rows):
    """Which tested level the untouched starting pair matches, from its cell pitch (within ZOOM_MATCH_TOL).

    Returns {"text": ..., "level": matched level or None, "ratio": ...}; the pitch ratio is start / level, per
    eye where both were found, then averaged."""
    start = capture.get("start_zoom") or "unknown"
    entries = [e for s in capture["steps"] if s.get("zoom_role") == "start" for e in s["captures"]]
    if not entries:
        return {"text": f"start {start}: no pair captured at the starting zoom.", "level": None, "ratio": None}
    pair = decode_pair(files, entries[0]["folder"])
    pitch = {eye: zoom_check.cell_pitch_px(pair[EYES.index(eye)]) for eye in EYES}
    by_level = {}
    for r in rows:
        if r["level"] and r["pitch_px"] and pitch.get(r["eye"]):
            by_level.setdefault(r["level"], []).append(pitch[r["eye"]] / r["pitch_px"])
    if not by_level:
        return {"text": f"start {start}: the board was not found in the starting pair (or at any tested level).",
                "level": None, "ratio": None}
    ratios = {level: sum(v) / len(v) for level, v in by_level.items()}
    level = min(ratios, key=lambda k: abs(ratios[k] - 1))
    ratio = round(ratios[level], 2)
    if abs(ratios[level] - 1) <= ZOOM_MATCH_TOL:
        return {"text": f"start {start} matches {level} (ratio {ratio:.2f})", "level": level, "ratio": ratio}
    return {"text": f"start {start} matches none of the tested levels (closest {level}, ratio {ratio:.2f})",
            "level": None, "ratio": ratio}


def analyze_zoom(capture, files):
    """Cell pitch per zoom level, grouping pairs by each capture's own read-back, not by the step's request.

    A pair whose read-back differs from its step's request is a finding, but counts under its real level."""
    findings = []
    if bundle_geometry(capture, files)[0] == "sim":
        findings.append(SIM_ZOOM_NOTE)
    groups = {}  # (level or None, eye) -> {"steps", "requested", "captures", "pitches"}
    for step in capture["steps"]:
        if not step.get("requested_zoom"):
            continue  # a head, start or restore step
        entries = step["captures"]
        recorded = [e["zoom_level"] for e in entries]
        seen = sorted({z for z in recorded if z})
        if not entries:
            findings.append(f"{step['label']}: no capture.")
        if recorded.count(None):
            findings.append(f"{step['label']}: zoom read-back missing for {recorded.count(None)} of "
                            f"{len(recorded)} capture(s); the level is unknown, not assumed to be the requested one.")
        if len(seen) > 1:
            findings.append(f"{step['label']}: mixed zoom read-backs within the step ({', '.join(seen)}).")
        for n, entry in enumerate(entries, 1):
            level = entry["zoom_level"]  # only the cameras' own read-back names the level
            if level and level != step["requested_zoom"]:
                findings.append(f"{step['label']} (pair {n}): requested {step['requested_zoom']} but the cameras "
                                f"read back {level}; its pitch is counted under {level}.")
            pair = decode_pair(files, entry["folder"])
            for eye in EYES:
                group = groups.setdefault((level, eye), {"steps": [], "requested": set(), "captures": 0,
                                                         "pitches": []})
                if step["label"] not in group["steps"]:
                    group["steps"].append(step["label"])
                group["requested"].add(step["requested_zoom"])
                group["captures"] += 1
                pitch = zoom_check.cell_pitch_px(pair[EYES.index(eye)])
                if pitch:
                    group["pitches"].append(pitch)
    order = {level: n for n, level in enumerate(ZOOM_READBACK)}
    rows = [{"step": ", ".join(g["steps"]), "level": level, "requested_zoom": sorted(g["requested"]), "eye": eye,
             "captures": g["captures"], "found": len(g["pitches"]),
             "readback_missing": g["captures"] if level is None else 0,
             "pitch_px": round(statistics.median(g["pitches"]), 2) if g["pitches"] else None}
            for (level, eye), g in sorted(groups.items(), key=lambda kv: (order.get(kv[0][0], 99), kv[0][1]))]
    zoom_check.summarize(rows)
    levels = {r["level"] for r in rows if r["pitch_px"] and r["level"]}
    ratios = [r["pitch_vs_widest"] for r in rows if r["pitch_vs_widest"] and r["level"] not in (SCENE_ZOOM, None)]
    if len(levels) < 2:
        findings.append("Fewer than two zoom levels with a found board: the board was not fully in view.")
    elif ratios and all(abs(x - 1) < ZOOM_CHANGE_MIN for x in ratios):
        findings.append("The cell pitch did not change between levels: the zoom did not change "
                        "(dry-run, or the command failed).")
    pitch = {(r["level"], r["eye"]): r["pitch_px"] for r in rows if r["pitch_px"] and r["level"]}
    widest_ok = None
    if SCENE_ZOOM in levels and len(levels) > 1:
        widest_ok = all(pitch[(SCENE_ZOOM, e)] <= min(p for (lv, ee), p in pitch.items() if ee == e)
                        for e in EYES if (SCENE_ZOOM, e) in pitch)
        if not widest_ok:
            findings.append(f"{SCENE_ZOOM} does not have the smallest cell pitch: it is not the widest view.")
    reads = start_reads(capture)
    if len(set(reads)) > 1:
        findings.append(f"The starting zoom was read {len(reads)} times with different results "
                        f"({', '.join(reads)}); the recorded start is the first complete read, later reads are extra "
                        "read-backs.")
    status, restore = restore_findings(capture)
    findings.extend(restore)
    refocus = refocus_rows(capture)
    findings.extend(f"{r['step']} ({r['eye']}): {r['note']}" for r in refocus
                    if r["outcome"] in ("no_focus_effect", "command_failed", "unmeasurable") and r["note"])
    return {"kind": "zoom", "start_lens": capture.get("start_lens"), "refocus": refocus, "rows": rows,
            "scene_zoom": SCENE_ZOOM, "scene_zoom_is_widest": widest_ok,
            "start_zoom": capture.get("start_zoom"), "start_match": start_match(capture, files, rows),
            "restore_status": status, "findings": findings}


def analyze_focus(capture, files):
    """#77: the Focus check's lens states, sweep curves, sharpness before and after, and autofocus comparison."""
    findings = []
    record = json.loads(files["focus/run_record.json"]) if "focus/run_record.json" in files else {}
    start = capture.get("start_lens") or record.get("start_lens")
    if start is None:
        findings.append("The starting zoom and focus were not read (or not both eyes' before a command): they could "
                        "not be restored exactly.")
    eyes = {}
    for eye in EYES:
        sweeps = [r for r in record.get("sweeps", []) if r["eye"] == eye]
        last = sweeps[-1] if sweeps else None
        autofocus = [r for r in record.get("autofocus", []) if r["eye"] == eye]
        finish = [r for r in record.get("finish", []) if r["eye"] == eye]
        row = {"start": (start or {}).get(eye), "sweep": None, "autofocus": None, "finish": None}
        if last:
            curve = last.get("curve") or []
            best = max(curve, key=lambda p: p["laplacian_var"], default=None)
            row["sweep"] = {"outcome": last.get("outcome"), "range": last.get("range"), "zoom": last.get("zoom"),
                            "points": len(curve), "start_focus": last.get("start_focus"), "chosen": last.get("chosen"),
                            "peak_focus": best and best["focus"],
                            "peak_laplacian_var": best and best["laplacian_var"],
                            "start_laplacian_var": next((p["laplacian_var"] for p in curve
                                                         if p["focus"] == last.get("start_focus")), None),
                            "flat": last.get("outcome") == "no_focus_effect",
                            "dry_run": last.get("outcome") == "dry_run",
                            "peak_at_range_edge": last.get("peak_at_range_edge"), "verify_ok": last.get("verify_ok"),
                            "lens_after": last.get("lens_after"), "note": last.get("note")}
            if last.get("outcome") == "no_focus_effect":
                findings.append(f"{eye}: {focus_mod.NO_EFFECT} (the sharpness barely changed over the range "
                                f"{last['range'][0]}-{last['range'][1]}); the starting focus {last['start_focus']} was "
                                "kept. Expected in the simulator; on the robot it means a broken or unpowered focus "
                                "motor, or a scene with no texture.")
            elif last.get("outcome") not in ("applied", "dry_run"):
                findings.append(f"{eye}: sweep {last.get('outcome')}: {last.get('note')}")
            if last.get("outcome") == "dry_run":
                findings.append(f"{eye}: the sweep was a dry run (no focus command was sent): no curve.")
            if last.get("peak_at_range_edge"):
                findings.append(f"{eye}: the sharpest focus {last['chosen']} is at the edge of Pollen's range: the "
                                "true peak may lie outside it.")
            if last.get("verify_ok") is False:
                findings.append(f"{eye}: {last.get('note')}")
        if autofocus:
            a = autofocus[-1]
            row["autofocus"] = {"outcome": a.get("outcome"), "focus_before": (a.get("lens_before") or {}).get("focus"),
                                "focus_after": (a.get("lens_after") or {}).get("focus"),
                                "laplacian_before": (a.get("sharpness_before") or {}).get("laplacian_var"),
                                "laplacian_after": (a.get("sharpness_after") or {}).get("laplacian_var")}
            if a.get("outcome") == "failed":
                findings.append(f"{eye}: Pollen's autofocus failed ({(a.get('command') or {}).get('error')}): is the "
                                "reachy_focus node running?")
        if finish:
            f = finish[-1]
            row["finish"] = {"choice": f.get("choice"), "ok": f.get("ok"), "dry_run": f.get("dry_run"),
                             "target": f.get("target"), "after": f.get("after") or f.get("lens_now"),
                             "manual": f.get("manual")}
            if f.get("manual"):
                findings.append(f"{eye}: {f.get('note')}")
            elif f.get("dry_run"):
                findings.append(f"{eye}: the finish step ({f.get('choice')}) was a dry run: nothing was sent.")
        eyes[eye] = row
    pairs = []
    for step in capture["steps"]:
        if step.get("focus") != "measure":
            continue
        measured = {r["eye"]: r for r in step.get("focus_results") or [] if r.get("action") == "measure"}
        for entry in step["captures"]:
            pair = decode_pair(files, entry["folder"])
            for eye in EYES:
                gray = focus_mod.to_gray(pair[EYES.index(eye)])
                mask, source = focus_mod.board_region(gray)
                numbers = focus_mod.sharpness(gray, mask)
                pairs.append({"step": step["label"], "pair": entry["pair_id"], "eye": eye, "region": source,
                              "laplacian_var": round(numbers["laplacian_var"], 2),
                              "canny_density": round(numbers["canny_density"], 5),
                              "viewer_measure": {k: (round(measured[eye][k], 4) if eye in measured else None)
                                                 for k in ("laplacian_var", "canny_density")},
                              "focus": entry.get("focus")})
    if len({p["step"] for p in pairs}) < 2:
        findings.append("Fewer than two sharpness steps with a pair: no before/after comparison.")
    by_eye = {}
    for p in pairs:
        by_eye.setdefault(p["eye"], []).append(p)
    for eye, rows in by_eye.items():
        if len(rows) >= 2 and rows[0]["laplacian_var"] > 0:
            ratio = rows[-1]["laplacian_var"] / rows[0]["laplacian_var"]
            eyes[eye]["pair_sharpness_ratio"] = round(ratio, 2)
    return {"kind": "focus", "start_lens": start, "eyes": eyes, "pairs": pairs,
            "sim": bundle_geometry(capture, files)[0] == "sim", "findings": findings}


def depth_verdict(row):
    needs = row["target_needs_disparity_px"]
    if row["within_target"]:
        return "within 15 mm"
    if needs < SUBPIXEL_LIMIT_PX:
        return (f"outside 15 mm; the target needs disparity good to {needs:.2f} px here, tighter than "
                f"sub-pixel matching ({SUBPIXEL_LIMIT_PX} px) promises; error equals "
                f"{row['implied_disparity_px']:.2f} px of disparity. Record the measured bound.")
    return (f"outside 15 mm; error equals {row['implied_disparity_px']:.2f} px of disparity and the target needs "
            f"{needs:.2f} px or better: a calibration/matching problem, not just range.")


def profile_constants(depth, shape):
    """(f, B) of the profile at this image size: the rectified focal length in px and the baseline |T| in m."""
    g = depth.geometry
    g.prepare(shape)
    return float(g.rectification[2][0, 0]), float(np.linalg.norm(g.T))


def sensitivity_constants(capture, files, depth, focal_px=None, baseline_m=None):
    """f and B for dZ = Z^2 / (f B): the profile's unless overridden; the nominal constants without a profile."""
    source = "override"
    if focal_px is None or baseline_m is None:
        first = next((e for s in capture["steps"] for e in s["captures"]), None)
        if depth is not None and first is not None:
            f, b = profile_constants(depth, decode_pair(files, first["folder"])[1].shape)
            source = f"profile {depth.geometry.identity.get('profile_id') or depth.geometry.identity.get('id')}"
        else:
            f, b, source = SENSITIVITY_FOCAL_PX, SENSITIVITY_BASELINE_M, "nominal (no profile)"
        if focal_px is not None or baseline_m is not None:
            source += " with override"
        focal_px = f if focal_px is None else focal_px
        baseline_m = b if baseline_m is None else baseline_m
    return focal_px, baseline_m, source


def analyze_depth(capture, files, depth, roi=None, focal_px=None, baseline_m=None, measure=ruler.measure):
    focal_px, baseline_m, source = sensitivity_constants(capture, files, depth, focal_px, baseline_m)
    rows = []
    for step in capture["steps"]:
        if step["distance_m"] is None:
            continue
        values = []
        for entry in step["captures"]:
            left, right = decode_pair(files, entry["folder"])
            z, _ = measure(depth, left, right, roi or ruler.default_roi(right.shape))
            values.append(z)
        good = [v for v in values if v is not None]
        sens = sensitivity_mm_per_px(step["distance_m"], focal_px, baseline_m)
        row = {"ruler_m": step["distance_m"], "pairs_total": len(values), "pairs_measured": len(good),
               "sensitivity_mm_per_px": round(sens, 1),
               "target_needs_disparity_px": round(TOLERANCE_M * 1000 / sens, 2)}
        if not good:
            row.update(measured_z_m=None, within_target=False, verdict="no stereo measurement")
        else:
            row.update(ruler.evaluate(step["distance_m"], statistics.median(good)),
                       spread_mm=round((max(good) - min(good)) * 1000, 1))
            row["implied_disparity_px"] = round(abs(row["error_mm"]) / sens, 2)
            row["verdict"] = depth_verdict(row)
        rows.append(row)
    checks = [step for step in capture["steps"] if step.get("zoom_role") == "check"]
    unread = ["The zoom was not read at setup: the result applies only at the zoom recorded in the bundle."
              ] if checks and not any(step.get("zoom_commands") for step in checks) else []
    warnings = unread + sorted({r["warning"] for step in capture["steps"] if step.get("zoom_role") == "check"
                       for r in step.get("zoom_commands") or [] if r.get("warning")})
    return {"kind": "depth", "tolerance_mm": TOLERANCE_M * 1000, "focal_px": round(focal_px, 1),
            "baseline_m": round(baseline_m, 4), "sensitivity_source": source, "rows": rows,
            "findings": warnings}


def kabsch(source, target):
    """Rotation R and translation t with target ~ source @ R.T + t (least squares, proper rotation)."""
    cs, ct = source.mean(0), target.mean(0)
    u, _, vt = np.linalg.svd((source - cs).T @ (target - ct))
    d = np.sign(np.linalg.det(vt.T @ u.T))
    r = vt.T @ np.diag([1, 1, d]) @ u.T
    return r, ct - cs @ r.T


def board_centre_camera(depth, left, right):
    """Centre of the taped grid (the board frame's origin) in the original right camera frame, metres.

    Grid corners found in both eyes (derive_stereo_calibration's finder) are triangulated with the
    profile, as check_depth_error.py does; the known board layout is fitted to them rigidly.
    Returns (xyz or None, detail). The detail also holds the board's orientation for its yaw (#96): the
    direction of +x (toward the far row, across the grid's rows) from a second fit to the far and middle rows
    alone, because the near row is often clipped by the robot's chest and its corners then turn the fit."""
    g = depth.geometry
    g.prepare(right.shape)
    found = [grid.board_points_detail(left, "left", g, near_row_hidden=True),
             grid.board_points_detail(right, "right", g, near_row_hidden=True)]
    if None in found:
        return None, {"reason": "grid not found in " + " and ".join(e for e, f in zip(EYES, found) if f is None)}
    tables = [{(round(o[0] * 1000), round(o[1] * 1000)): px for o, px in zip(f["obj"], f["img"])} for f in found]
    shared = sorted(set(tables[0]) & set(tables[1]))
    if len(shared) < 4:
        return None, {"reason": f"only {len(shared)} grid corners seen by both eyes"}
    pl = check.to_rectified([tables[0][k] for k in shared], g, 0)
    pr = check.to_rectified([tables[1][k] for k in shared], g, 1)
    xyz_rect = cv2.perspectiveTransform(np.stack([pl[:, 0], pl[:, 1], pl[:, 0] - pr[:, 0]], axis=1)
                                        .reshape(-1, 1, 3).astype(np.float64), g.Q).reshape(-1, 3)
    right_cam = (xyz_rect @ g.rectification[0]) @ g.R.T + g.T  # rectified left -> left -> right camera
    board = np.array([[k[0] / 1000, k[1] / 1000, 0.0] for k in shared])
    rotation, centre = kabsch(board, right_cam)
    fit = np.linalg.norm(board @ rotation.T + centre - right_cam, axis=1)
    detail = {"corners": len(shared), "fit_rms_mm": round(float(np.sqrt((fit ** 2).mean()) * 1000), 1),
              "cells": len(shared) // 4}
    if detail["cells"] < 9:
        detail["cells_note"] = f"{detail['cells']} of 9 cells (near row hidden)"
    clear = board[:, 0] > -grid.PITCH / 2
    if clear.sum() < MIN_YAW_CORNERS:
        clear = np.ones(len(board), bool)
    turn, offset = kabsch(board[clear], right_cam[clear])
    residual = np.linalg.norm(board[clear] @ turn.T + offset - right_cam[clear], axis=1)
    spread = board[clear][:, :2] - board[clear][:, :2].mean(axis=0)
    detail.update(x_axis_camera=[round(float(v), 6) for v in turn[:, 0]], yaw_corners=int(clear.sum()),
                  # one standard error of a rotation fitted to n corners at an RMS radius r: rms / (r sqrt n)
                  yaw_sigma_deg=round(float(np.degrees(np.sqrt((residual ** 2).mean())
                                                       / (np.sqrt((spread ** 2).sum(axis=1).mean())
                                                          * np.sqrt(clear.sum())))), 3))
    return centre, detail


def torso_yaw_deg(x_axis_camera, pose):
    """The heading of the board's +x axis about the torso's +z, degrees, from its direction in the camera."""
    ahead, origin = camera_to_torso(np.array([x_axis_camera, [0.0, 0.0, 0.0]], float), pose)
    direction = ahead - origin
    return float(np.degrees(np.arctan2(direction[1], direction[0])))


def mean_angle_deg(angles):
    """The circular mean of angles in degrees, and the largest turn from it."""
    radians = np.radians(angles)
    mean = float(np.degrees(np.arctan2(np.sin(radians).mean(), np.cos(radians).mean())))
    return mean, float(max(abs((a - mean + 180.0) % 360.0 - 180.0) for a in angles))


def analyze_head(capture, files, depth):
    """Board centre in the torso frame per head pose, from stereo and the recorded neck angles; its spread."""
    rows, findings, poses, turns = [], [], {}, {}
    for step in capture["steps"]:
        if not step["captures"]:
            continue
        for entry in step["captures"]:
            row = {"step": step["label"], "preset": step.get("requested_head"),
                   "commanded_deg": step.get("requested_head_deg"), "neck_deg": entry.get("neck_deg"),
                   "head_mode": (entry.get("head_command") or {}).get("mode"), "folder": entry["folder"]}
            centre, detail = board_centre_camera(depth, *decode_pair(files, entry["folder"]))
            row.update(detail)
            if centre is not None:
                row["centre_camera_m"] = centre.round(4).tolist()
                if row["neck_deg"] is None:
                    row["reason"] = "no neck read-back recorded; cannot place in the torso frame"
                else:
                    pose = {name: {"present_deg": value} for name, value in row["neck_deg"].items()}
                    torso = camera_to_torso(centre, pose)
                    row["centre_torso_m"] = torso.round(4).tolist()
                    row["yaw_deg"] = round(torso_yaw_deg(row["x_axis_camera"], pose), 3)
                    poses.setdefault(step["label"], []).append((torso, row["neck_deg"]))
                    turns.setdefault(step["label"], []).append(row)
            if "reason" in row:
                findings.append(f"{step['label']} ({entry['folder']}): {row['reason']}.")
            rows.append(row)
    per_pose = {label: (np.median([t for t, _ in items], axis=0), items[0][1]) for label, items in poses.items()}
    result = {"kind": "head", "rows": rows, "spread_limit_mm": HEAD_SPREAD_LIMIT_MM, "poses": {
        label: {"centre_torso_m": c.round(4).tolist(), "neck_deg": n,
                "preset": turns[label][0]["preset"],
                "yaw_deg": round(mean_angle_deg([r["yaw_deg"] for r in turns[label]])[0], 3)}
        for label, (c, n) in per_pose.items()}}
    if per_pose:
        mean, deviation_deg = mean_angle_deg([p["yaw_deg"] for p in result["poses"].values()])
        result["yaw"] = {"mean_deg": round(mean, 3), "max_deviation_deg": round(deviation_deg, 3),
                         "fit_sigma_deg": max(r["yaw_sigma_deg"] for found in turns.values() for r in found)}
    if len(per_pose) < 2:
        findings.append("Fewer than two head poses with the board found: the spread cannot be assessed.")
        result.update(spread=None, findings=findings)
        return result
    centres = np.array([c for c, _ in per_pose.values()])
    mean = centres.mean(0)
    deviation = np.linalg.norm(centres - mean, axis=1) * 1000
    result["spread"] = {"mean_torso_m": mean.round(4).tolist(),
                        "std_mm": (centres.std(0) * 1000).round(1).tolist(),
                        "range_mm": ((centres.max(0) - centres.min(0)) * 1000).round(1).tolist(),
                        "max_deviation_mm": round(float(deviation.max()), 1),
                        "worst_pose": list(per_pose)[int(deviation.argmax())]}
    necks = np.array([[n[k] for k in sorted(n)] for _, n in per_pose.values()])
    if np.all(necks.max(0) - necks.min(0) < SAME_POSE_DEG):
        findings.append("Every pose has the same neck read-back: the head did not move (dry-run?), so the spread "
                        "says nothing about the neck calibration.")
    if deviation.max() > HEAD_SPREAD_LIMIT_MM:
        findings.append(f"The board centre moves by up to {deviation.max():.0f} mm across head poses "
                        f"({result['spread']['worst_pose']} worst; limit {HEAD_SPREAD_LIMIT_MM:.0f} mm): the neck "
                        "read-back or the URDF head transform does not describe this head.")
    result["findings"] = findings
    return result


def wav_samples(data):
    """(samples as a float array of shape (frames, channels), rate) of 16-bit PCM WAV bytes."""
    with wave.open(io.BytesIO(data), "rb") as clip:
        if clip.getsampwidth() != 2:
            raise ValueError(f"{clip.getsampwidth() * 8}-bit samples; the analyser reads 16-bit PCM")
        channels, rate, raw = clip.getnchannels(), clip.getframerate(), clip.readframes(clip.getnframes())
    return np.frombuffer(raw, "<i2").astype(np.float64).reshape(-1, channels), rate


def dbfs(value):
    """Level in dBFS of a 16-bit amplitude, or None for digital silence."""
    return round(20 * math.log10(value / 32768.0), 1) if value > 0 else None


def channel_levels(samples):
    """Per channel: RMS and peak in dBFS and the fraction of samples at full scale."""
    if not len(samples):
        return [{"rms_dbfs": None, "peak_dbfs": None, "clipped_fraction": 0.0} for _ in range(samples.shape[1])]
    rms = np.sqrt((samples ** 2).mean(axis=0))
    peak = np.abs(samples).max(axis=0)
    clipped = (np.abs(samples) >= CLIP_LEVEL).mean(axis=0)
    return [{"rms_dbfs": dbfs(r), "peak_dbfs": dbfs(p), "clipped_fraction": round(float(c), 5)}
            for r, p, c in zip(rms, peak, clipped)]


def last_take(step, files):
    """(clip name, bytes) of a recording step's last take, or (None, None)."""
    clips = step.get("clips") or []
    return (clips[-1], files[clips[-1]]) if clips else (None, None)


def analyze_sound(capture, files):
    """Per-channel levels of the loopback and baseline recordings, their margin, and the operator's answers."""
    findings, clips, answers = [], {}, {}
    backend = capture.get("backend")
    if not capture.get("helper_status"):
        findings.append("The helper status was not checked: the backend and devices are unknown.")
    if backend == "fake":
        findings.append("Fake backend: the recordings are synthetic, not a real speaker or microphone.")
    for step in capture["steps"]:
        sound = step.get("sound")
        results = step.get("sound_results") or []
        if sound in ("tone", "say"):
            outcome = results[-1]["outcome"] if results else None
            answer = step.get("answer")
            answers[step["id"]] = {"label": step["label"], "outcome": outcome,
                                   "heard": None if answer is None else answer["heard"],
                                   "volume_note": (answer or {}).get("volume_note", "")}
            if outcome == "skipped":
                findings.append(f"{step['label']}: skipped ({results[-1].get('note')}).")
            elif outcome not in ("played", "spoken"):
                findings.append(f"{step['label']}: not played"
                                + (f" ({results[-1].get('error')})." if outcome == "failed" else "."))
            elif answer is None:
                findings.append(f"{step['label']}: played, but the operator did not answer heard / not heard.")
            elif not answer["heard"]:
                findings.append(f"{step['label']}: NOT HEARD by the operator: check the speaker, its cable and "
                                "the system volume (docs/SOUND_CHECK.md).")
        elif sound in ("loopback", "baseline"):
            name, data = last_take(step, files)
            if data is None:
                findings.append(f"{step['label']}: no recording.")
                continue
            try:
                samples, rate = wav_samples(data)
            except (wave.Error, EOFError, ValueError) as exc:
                findings.append(f"{step['label']}: {name} is not readable ({exc}).")
                continue
            clips[sound] = {"clip": name, "takes": len(step.get("clips") or []), "rate": rate,
                            "seconds": round(len(samples) / rate, 3), "channels": samples.shape[1],
                            "levels": channel_levels(samples)}
    found = max((c["channels"] for c in clips.values()), default=0)
    layout = capture.get("channel_layout") or (capture.get("helper_status") or {}).get("channel_layout") or {}
    layout_name = layout.get("name") or "plain"
    plain = layout_name == "plain"
    roles = [] if plain else list(layout.get("roles") or [])
    expected = SOUND_CHANNELS_EXPECTED if plain else int(layout.get("channels") or len(roles))
    rows, notes = [], []
    for index in range(found):
        role = roles[index] if index < len(roles) else "mic"
        # The ReSpeaker firmware numbers its channels from 0; a plain layout counts from 1, as before.
        row = {"channel": index + (1 if plain else 0), "role": role}
        name = f"Channel {row['channel']}" + ("" if plain else f" ({role})")
        for sound in ("loopback", "baseline"):
            levels = clips.get(sound, {}).get("levels") or []
            level = levels[index] if index < len(levels) else {}
            row[f"{sound}_rms_dbfs"], row[f"{sound}_peak_dbfs"] = level.get("rms_dbfs"), level.get("peak_dbfs")
            row[f"{sound}_clipped_fraction"] = level.get("clipped_fraction")
        loud, quiet = row["loopback_rms_dbfs"], row["baseline_rms_dbfs"]
        row["margin_db"] = round(loud - quiet, 1) if loud is not None and quiet is not None else None
        heard = [row[f"{s}_rms_dbfs"] for s in ("loopback", "baseline") if s in clips]
        both = {"loopback", "baseline"} <= set(clips)
        tone_margin = loud is not None and (quiet is None or loud - quiet >= MIN_MARGIN_DB)
        # The reference is silent in the baseline by design: it is judged only on carrying the tone.
        row["dead"] = None if role == "reference" else all(v is None or v < DEAD_DBFS for v in heard)
        row["clipped"] = any((row[f"{s}_clipped_fraction"] or 0) > CLIP_FRACTION for s in ("loopback", "baseline"))
        row["hears_tone"] = tone_margin if role == "mic" and both and not row["dead"] else None
        row["carries_tone"] = tone_margin if role == "reference" and both else None
        rows.append(row)
        if row["dead"]:
            findings.append(f"{name} is dead: below {DEAD_DBFS:.0f} dBFS in every recording.")
        if row["clipped"]:
            findings.append(f"{name} clips (more than {CLIP_FRACTION:.1%} of samples at full "
                            "scale): lower the speaker volume or the capture gain.")
        if row["hears_tone"] is False:
            findings.append(f"{name} barely hears the tone: the loopback is "
                            f"{row['margin_db']:+.1f} dB over the baseline (needs {MIN_MARGIN_DB:+.0f} dB).")
        if row["carries_tone"] is False:
            findings.append(f"{name} does not carry the tone: the tone did not play through the ReSpeaker's own "
                            "output (is the speaker on another sound card?), so the reference cannot serve echo "
                            "cancellation.")
        if role == "processed" and PROCESSED_NOTE not in notes:
            notes.append(PROCESSED_NOTE)
    if clips and found != expected:
        findings.append(f"{found} channel(s) found, not {SOUND_CHANNELS_EXPECTED}: the capture device is not the "
                        "4-channel ReSpeaker input (see docs/SOUND_CHECK.md)." if plain else
                        f"{found} channel(s) found, but the {layout_name} layout defines {expected}: the firmware "
                        "or --record-device does not match --channel-layout (see docs/SOUND_CHECK.md).")
    if len({c["channels"] for c in clips.values()}) > 1:
        findings.append("The loopback and the baseline have different channel counts.")
    return {"kind": "sound", "backend": backend, "tts": (capture.get("helper_status") or {}).get("tts"),
            "channel_layout": layout_name, "channels_expected": expected, "channels_found": found,
            "min_margin_db": MIN_MARGIN_DB,
            "recordings": {k: {key: v for key, v in c.items() if key != "levels"} for k, c in clips.items()},
            "rows": rows, "answers": answers, "notes": notes, "findings": findings}


#: Gripper range: the run-record versions this analyser reads (docs/gripper-capture-format.md).
GRIPPER_FORMATS = (1,)
#: The sim's validated release opening; the capture asks whether the real gripper can reach it.
GRIPPER_RELEASE_DEG = -68.0
GRIPPER_REST_SAMPLES = 3  # the first samples of a move, before the gripper has moved, are its rest readings


def linear_slope(points):
    """Least-squares slope of (t, y) points, or None for fewer than two distinct times."""
    if len(points) < 2:
        return None
    t = [p[0] for p in points]
    y = [p[1] for p in points]
    mt, my = statistics.fmean(t), statistics.fmean(y)
    den = sum((a - mt) ** 2 for a in t)
    return None if den == 0 else sum((a - mt) * (b - my) for a, b in zip(t, y)) / den


def analyze_gripper(capture, files):
    """The range, the ends, -68, open()/close(), the force sensor's zero and drift, and every abort."""
    findings, notes = [], []
    record = json.loads(files["gripper/run_record.json"]) if "gripper/run_record.json" in files else {}
    version = record.get("format_version", capture.get("format_version"))
    if version not in GRIPPER_FORMATS:
        return {"kind": "gripper", "format_version": version, "readable": False, "notes": notes,
                "findings": [f"format_version {version!r} is not one this analyser reads (known: "
                             f"{list(GRIPPER_FORMATS)}); nothing was analysed."]}
    rows = []
    for row in csv.DictReader(io.StringIO(files.get("gripper/samples.csv", b"").decode())):
        def num(key):
            try:
                return float(row[key]) if row.get(key) not in (None, "") else None
            except ValueError:
                return None
        rows.append({"step": row["step_id"], "attempt": int(row["attempt"]), "t": num("time_s"),
                     "target": num("target_deg"), "present": num("present_deg"), "load": num("load"),
                     "force": num("force"), "temperature": num("temperature_c")})
    if not rows:
        findings.append("No gripper samples in the bundle: nothing moved (a dry run, or every move was refused).")
    present = [r["present"] for r in rows if r["present"] is not None]
    by_direction = {}
    for direction in ("open", "shut"):
        values = [r["present"] for r in rows
                  if r["step"].startswith(f"gripper_{direction}_") and r["present"] is not None]
        if values:
            by_direction[direction] = {"min_deg": round(min(values), 2), "max_deg": round(max(values), 2),
                                       "samples": len(values)}
    steps = [s for s in capture["steps"] if s.get("gripper") == "move"]
    moves = [(s["id"], cmd) for s in steps for cmd in s.get("gripper_commands") or []]
    outcomes = {}
    for _, cmd in moves:
        outcomes[cmd.get("outcome")] = outcomes.get(cmd.get("outcome"), 0) + 1
    ends = []
    for step_id, cmd in moves:
        if cmd.get("outcome") == "end_stop":
            ends.append({"step": step_id, "target_deg": cmd.get("target_deg"),
                         "stopped_at_deg": (cmd.get("readback") or {}).get("position_deg")})
    aborts = [{"step": step_id, "outcome": cmd.get("outcome"), "target_deg": cmd.get("target_deg"),
               "at_deg": (cmd.get("readback") or {}).get("position_deg")}
              for step_id, cmd in moves
              if cmd.get("outcome") in ("temperature", "load", "force", "stop", "timeout", "error")]
    aborts += [{"step": None, "outcome": e.get("action"), "target_deg": None, "at_deg": None}
               for e in record.get("gripper_events") or []]
    lowest = min(present) if present else None
    reached_68 = lowest is not None and lowest <= GRIPPER_RELEASE_DEG + GRIPPER_FOLLOW_TOL_DEG
    if present and not reached_68:
        findings.append(f"The gripper opened to {lowest:.1f} deg only: the sim's {GRIPPER_RELEASE_DEG:g} deg release "
                        "is NOT reachable on this robot (the sim's validated release opens to it).")
    for end in ends:
        findings.append(f"{end['step']}: the position stopped following at {end['stopped_at_deg']} deg (target "
                        f"{end['target_deg']}): a mechanical end.")
    for abort in aborts:
        findings.append(f"ABORT {abort['outcome']} at {abort['step'] or 'a Stop between steps'}: the gripper was "
                        "released and the run took no further moves.")
    # force sensor: the Stage 0 zero, and drift over the run from the rest readings at the start of each move
    zero = record.get("force_zero")
    forces = [(r["t"], r["force"]) for r in rows if r["force"] is not None and r["t"] is not None]
    rest = []
    seen = {}
    for r in rows:
        key = (r["step"], r["attempt"])
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= GRIPPER_REST_SAMPLES and r["force"] is not None and r["t"] is not None:
            rest.append((r["t"], r["force"]))
    force = {"zero": zero, "samples": len(forces)}
    if forces:
        values = [f for _, f in forces]
        force.update(min=min(values), max=max(values), span=round(max(values) - min(values), 4))
        if zero is not None:
            force["max_abs_from_zero"] = round(max(abs(v - zero) for v in values), 4)
        if len(rest) >= 2:
            slope = linear_slope(rest)
            force["rest_first"], force["rest_last"] = rest[0][1], rest[-1][1]
            force["drift_total"] = round(rest[-1][1] - rest[0][1], 4)
            force["drift_per_min"] = None if slope is None else round(slope * 60, 4)
    else:
        findings.append("The force sensor gave no readings (unreadable or absent): its zero and drift are unknown.")
    if zero is None:
        notes.append("Stage 0 did not read the force sensor, so no zero was recorded and moves were checked against 0.")
    loads = [abs(r["load"]) for r in rows if r["load"] is not None]
    temps = [r["temperature"] for r in rows if r["temperature"] is not None]
    if not loads:
        notes.append("present_load gave no readings (the SDK's Joint documentation calls it unreliable).")
    stage0 = (record.get("step0") or {}).get("stage0") or {}
    open_close = record.get("sdk_open_close") or {}
    return {"kind": "gripper", "format_version": version, "readable": True, "sdk_version": record.get("sdk_version"),
            "utc_time": record.get("utc_time"), "code_sha": record.get("code_sha"),
            "range_deg": None if not present else {"min": round(min(present), 2), "max": round(max(present), 2),
                                                   "span": round(max(present) - min(present), 2)},
            "by_direction": by_direction, "moves": outcomes, "ends": ends,
            "reaches_release_deg": {"target": GRIPPER_RELEASE_DEG, "lowest_deg": None if lowest is None
                                    else round(lowest, 2), "reached": bool(reached_68)},
            "sdk_open_close": open_close, "force": force,
            "peak_abs_load": max(loads) if loads else None, "peak_temperature_c": max(temps) if temps else None,
            "stage0": {k: stage0.get(k) for k in ("position_deg", "goal_deg", "compliant", "torque_limit_pct",
                                                  "speed_limit_deg_s", "temperature_c", "present_load", "force")},
            "aborts": aborts, "notes": notes, "findings": findings}


def probe_reply(capture, files, name):
    """A probe's reply from its bundle file, or the capture.json summary if there is no file."""
    entry = (capture.get("probes") or {}).get(name) or {"outcome": "not_run", "reason": "not in the bundle"}
    data = files.get(entry.get("file") or f"probes/{name}.json")
    return json.loads(data) if data else entry


def probe_output(reply, index=0):
    """stdout and stderr of a probe's `index`th command, as one text ("" if it did not run)."""
    commands = reply.get("commands") or []
    if index >= len(commands):
        return ""
    return (commands[index].get("stdout") or "") + (commands[index].get("stderr") or "")


def card_lines(text):
    return [line.strip() for line in text.splitlines() if line.startswith("card ")]


def yaml_fields(text):
    """Dotted field paths of one `ros2 topic echo` message (leaves and lists), e.g. orientation.x."""
    paths, stack = [], []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped == "---" or stripped.startswith("- "):
            continue
        key, sep, _ = stripped.partition(":")
        if not sep:
            continue
        indent = len(line) - len(line.lstrip(" "))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, key))
        paths.append(".".join(k for _, k in stack))
    return [p for p in paths if not any(other.startswith(p + ".") for other in paths)]


def device_card(device):
    """The card an ALSA device name points at: '2' for hw:2,0, 'ArrayUAC10' for hw:CARD=ArrayUAC10,DEV=0."""
    match = re.match(r"^(?:plug)?hw:(?:CARD=)?([A-Za-z0-9_]+)", device or "")
    return match.group(1) if match else None


def camera_focus_line_kind(text):
    """'commented' (starts with #), 'definition' (a def, class or create_service line: the capability exists, nothing
    calls it here), 'active' (a call of something named ...homing or ...autofocus: it runs) or 'mention' (any other
    line that merely contains the word, e.g. a log message or a flag)."""
    stripped = text.strip()
    if stripped.startswith("#"):
        return "commented"
    if re.match(r"(async\s+)?(def|class)\s", stripped) or "create_service" in stripped:
        return "definition"
    return "active" if re.search(r"(homing|autofocus)\w*\s*\(", stripped, re.IGNORECASE) else "mention"


def camera_focus_result(reply, outcome):
    """#77: does the camera service home and autofocus at boot, and is a focus node running?

    The probe's grep lists every line of camera_zoom_service.py with 'homing' or 'autofocus'. A call that runs is an
    'active' line; commented-out lines and bare definitions do not run at boot. The node list is `ros2 node list`.
    The lines are reported in full so the reader can judge the heuristic."""
    if not reply or reply.get("outcome") == "not_run":
        return {"probe": outcome, "grep": None, "nodes": None,
                "findings": [], "summary": "not run" + (f" ({reply.get('reason')})" if reply.get("reason") else "")}
    commands = reply.get("commands") or []
    grep = next((c for c in commands if c.get("command", "").startswith("grep ")), None)
    nodes_cmd = next((c for c in commands if " node list" in c.get("command", "")), None)
    findings = []
    lines = {kind: {"active": [], "definition": [], "commented": [], "mention": []} for kind in ("homing", "autofocus")}
    if grep is not None:
        for line in (grep.get("stdout") or "").splitlines():
            number, _, text = line.partition(":")
            kind = "homing" if "homing" in text.lower() else "autofocus"
            lines[kind][camera_focus_line_kind(text)].append(
                {"line": int(number) if number.isdigit() else None, "text": text.strip()})
        for kind, what in (("homing", "home the lens"), ("autofocus", "autofocus")):
            found = lines[kind]
            if found["active"]:
                continue
            findings.append(f"#77: the camera service has no active {kind} call, so it does not {what} at boot "
                            f"({len(found['commented'])} commented, {len(found['definition'])} definition line(s)). "
                            "The lens may start un-homed and unfocused: run Focus check.")
    nodes = None
    if nodes_cmd is not None:
        nodes = [n.strip() for n in (nodes_cmd.get("stdout") or "").splitlines() if n.strip().startswith("/")]
        if not any("focus" in n.lower() for n in nodes):
            findings.append("#77: no focus node in `ros2 node list` (Pollen's autofocus needs the reachy_focus node): "
                            "the SDK's start_autofocus() will not work.")
    counts = lambda kind: "/".join(str(len(lines[kind][k])) for k in ("active", "definition", "commented"))  # noqa: E731
    summary = "; ".join(filter(None, [
        None if grep is None else f"homing lines {counts('homing')} and autofocus lines {counts('autofocus')} "
                                  "(active/definition/commented)",
        None if nodes is None else "focus node " + ("running" if any("focus" in n.lower() for n in nodes)
                                                    else "NOT running") + f" ({len(nodes)} nodes)"])) or "no output"
    return {"probe": outcome, "grep": None if grep is None else lines, "nodes": nodes, "findings": findings,
            "summary": summary}


def analyze_inventory(capture, files):
    """#7 (ReSpeaker, channels, firmware), #59 (speaker device), #6 (IMU), system and SDK, from the bundle."""
    findings = []
    status = capture.get("helper_status") or {}
    devices = status.get("devices") or {}
    listed = capture.get("probes") or {}
    order = [*(n for n in INVENTORY_PROBES if n in listed), *(n for n in listed if n not in INVENTORY_PROBES)]
    probes = {name: probe_reply(capture, files, name) for name in order}
    outcomes = {name: {"outcome": r.get("outcome"), "reason": r.get("reason")} for name, r in probes.items()}
    if probes and all(r.get("outcome") == "not_run" for r in probes.values()):
        findings.append("No NUC probe ran (" + (next(iter(probes.values())).get("reason") or "no reason") + "): "
                        "start the helper and the SSH tunnel, then run the NUC step again.")
    for name, r in probes.items():
        if r.get("outcome") == "failed":
            findings.append(f"Probe {name} failed: {r.get('reason')}.")

    sdk = capture.get("sdk") or {}
    sdk_result = {"version": sdk.get("sdk_version"), "joint_count": sdk.get("joint_count"),
                  "read_errors": sdk.get("errors") or [], "neck_sign_check": (sdk.get("neck_sign_check") or {}),
                  "grippers": sdk.get("grippers") or {}, "force_sensors": sdk.get("force_sensors") or {},
                  "fans": sdk.get("fans") or {}, "cameras": sdk.get("cameras") or {}}
    if not sdk:
        findings.append("The SDK reads were not taken.")
    for error in sdk_result["read_errors"]:
        findings.append(f"SDK read {error['read']} failed ({error['error']}).")

    audio = probes.get("audio_devices") or {}
    capture_cards, playback_cards = card_lines(probe_output(audio, 0)), card_lines(probe_output(audio, 1))
    usb = [line.strip() for line in probe_output(probes.get("usb") or {}).splitlines() if RESPEAKER_RE.search(line)]
    respeaker_cards = [line for line in capture_cards if RESPEAKER_RE.search(line)]
    hw = probes.get("audio_hw_params") or {}
    channels_text = None
    match = re.search(r"^CHANNELS:\s*(.+?)\s*$", probe_output(hw), re.MULTILINE)
    if match:
        channels_text = match.group(1)
    channels = int(channels_text) if channels_text and channels_text.isdigit() else None
    record_device = devices.get("record_device")
    looked = audio.get("outcome") == "ok" or (probes.get("usb") or {}).get("outcome") == "ok"
    # Not looked for (the probes did not run) is unknown, never "not found".
    respeaker = {"found": bool(respeaker_cards or usb) if looked else None, "capture_cards": respeaker_cards,
                 "usb": usb, "devices_probe": outcomes.get("audio_devices"), "usb_probe": outcomes.get("usb"),
                 "record_device": record_device, "channels": channels, "channels_text": channels_text,
                 "firmware": RESPEAKER_FIRMWARE.get(channels) if channels is not None else None,
                 "hw_params": outcomes.get("audio_hw_params")}
    if audio.get("outcome") == "ok" and not respeaker["found"]:
        findings.append("#7: no ReSpeaker in `arecord -l` or `lsusb`: is the array plugged in?")
    if channels is not None and channels not in RESPEAKER_FIRMWARE:
        findings.append(f"#7: the record device has {channels} channels, neither ReSpeaker firmware (6 or 1): is "
                        "--record-device the ReSpeaker?")
    card = device_card(record_device)
    if card and respeaker_cards and not any(re.match(rf"card {re.escape(card)}:|card \d+: {re.escape(card)} ", line)
                                            for line in respeaker_cards):
        findings.append(f"#7: --record-device {record_device} is not the ReSpeaker's card ({respeaker_cards[0]}).")

    speaker = {"playback_cards": playback_cards, "play_device": devices.get("play_device"),
               "listed": audio.get("outcome") == "ok", "devices_probe": outcomes.get("audio_devices")}
    play_card = device_card(speaker["play_device"])
    speaker["play_card"] = next((line for line in playback_cards if play_card and (
        line.startswith(f"card {play_card}:") or f": {play_card} " in line)), None)
    if audio.get("outcome") == "ok" and not playback_cards:
        findings.append("#59: `aplay -l` lists no playback device.")

    topics_text = probe_output(probes.get("ros2_topics") or {})
    topics = [line.strip() for line in topics_text.splitlines() if line.strip().startswith("/")]
    imu_reply = probes.get("imu") or {}
    info, sample = probe_output(imu_reply, 0), probe_output(imu_reply, 1)
    type_match = re.search(r"^Type:\s*(\S+)", info, re.MULTILINE)
    publishers = re.search(r"^Publisher count:\s*(\d+)", info, re.MULTILINE)
    imu = {"topic": status.get("imu_topic"), "outcome": imu_reply.get("outcome"), "reason": imu_reply.get("reason"),
           "helper_status": bool(status), "topics_probe": outcomes.get("ros2_topics"),
           "candidates": [t for t in topics if "imu" in t.lower()], "topic_count": len(topics),
           "type": type_match.group(1) if type_match else None,
           "publishers": int(publishers.group(1)) if publishers else None,
           "sample_fields": yaml_fields((imu_reply.get("commands") or [{}, {}])[1].get("stdout") or "")
           if len(imu_reply.get("commands") or []) > 1 else [],
           "sample_received": bool(sample.strip())}
    if imu["topic"] is None and status:
        findings.append("#6: no --imu-topic configured" + (f"; IMU-like topics: {', '.join(imu['candidates'])}"
                                                            if imu["candidates"] else "") + ".")
    elif imu["outcome"] == "ok" and imu["publishers"] == 0:
        findings.append(f"#6: {imu['topic']} has no publisher.")

    system_reply = probes.get("system") or {}
    values = system_reply.get("values") or {}
    system = {"os": (values.get("os_release") or {}).get("PRETTY_NAME"),
              "kernel": probe_output(system_reply).strip() or None, "python": values.get("python"),
              "helper_version": status.get("version")}
    camera_focus = camera_focus_result(probes.get("camera_focus") or {}, outcomes.get("camera_focus"))
    findings.extend(camera_focus["findings"])
    redaction = capture.get("redaction") or {}
    if redaction.get("viewer_replacements"):
        findings.append(f"The viewer's redaction pass removed {redaction['viewer_replacements']} item(s) the "
                        "helper's pass had missed: check the helper's version.")
    return {"kind": "inventory", "sdk": sdk_result, "probes": outcomes, "respeaker": respeaker, "speaker": speaker,
            "imu": imu, "system": system, "camera_focus": camera_focus,
            "operator": capture.get("operator") or {}, "redaction": redaction,
            "findings": findings}


def outcome_text(entry):
    if not entry:
        return "not run"
    text = "not run" if entry["outcome"] == "not_run" else entry["outcome"]
    return text + (f" ({entry['reason']})" if entry.get("reason") else "")


def print_inventory(result):
    sdk = result["sdk"]
    check = sdk["neck_sign_check"].get("result") or "not read"
    print(f"SDK: reachy-sdk {sdk['version'] or 'unknown'} · {sdk['joint_count'] or 0} joints · "
          f"{len(sdk['read_errors'])} read error(s) · neck sign check {check}")
    grippers = ", ".join(f"{n} {level_text(g['present_deg'])}°" for n, g in sdk["grippers"].items()) or "none"
    force = ", ".join(f"{n} {f['force']}" for n, f in sdk["force_sensors"].items()) or "none"
    fans = ", ".join(f"{n} {'on' if f['on'] else 'off' if f['on'] is not None else '?'}"
                     for n, f in sdk["fans"].items()) or "none"
    lens = "; ".join(f"{eye} zoom {c.get('zoom_level')} ({c.get('zoom')}), focus {c.get('focus')}"
                     for eye, c in sdk["cameras"].items() if c) or "none"
    print(f"  grippers: {grippers} · force: {force} · fans: {fans}")
    print(f"  cameras: {lens}")
    r = result["respeaker"]
    if r["found"] is None:
        where = "audio_devices " + outcome_text(r["devices_probe"]) + ", usb " + outcome_text(r["usb_probe"])
    else:
        where = "; ".join(r["capture_cards"] or r["usb"]) or "not in arecord -l or lsusb"
    if r["channels"] is not None:
        firmware = f"{r['channels']} channels on {r['record_device']}: " + (r["firmware"] or "not a ReSpeaker firmware")
    else:
        firmware = "channels unknown: audio_hw_params " + outcome_text(r["hw_params"])
    found = "unknown" if r["found"] is None else "found" if r["found"] else "NOT found"
    print(f"#7 ReSpeaker: {found} ({where}) · {firmware}")
    s = result["speaker"]
    if s["listed"]:
        configured = s["play_device"] or "system default"
        print(f"#59 speaker: playback devices: {'; '.join(s['playback_cards']) or 'none listed'} · helper "
              f"--play-device: {configured}" + (f" = {s['play_card']}" if s["play_card"] else ""))
    else:
        print("#59 speaker: unknown: audio_devices " + outcome_text(s["devices_probe"]))
    imu = result["imu"]
    if not imu["helper_status"]:
        print("#6 IMU: unknown: imu " + outcome_text({"outcome": imu["outcome"], "reason": imu["reason"]}))
    elif imu["topic"] is None:
        print("#6 IMU: no --imu-topic configured · IMU-like topics in ros2 topic list: "
              f"{', '.join(imu['candidates']) or 'none'} (of {imu['topic_count']})")
    else:
        print(f"#6 IMU: {imu['topic']} · {outcome_text({'outcome': imu['outcome'], 'reason': imu['reason']})} · "
              f"type {imu['type'] or 'unknown'} · publishers {imu['publishers']}" +
              (f" · sample fields: {', '.join(imu['sample_fields'])}" if imu["sample_fields"] else " · no sample"))
    sy = result["system"]
    print(f"system: {sy['os'] or 'OS unknown'} · {sy['kernel'] or 'kernel unknown'} · NUC Python "
          f"{sy['python'] or 'unknown'} · audio helper v{sy['helper_version'] or '?'}")
    print(f"#77 camera focus: {result['camera_focus']['summary']}")
    print("probes: " + " · ".join(f"{n} {outcome_text(e)}" for n, e in result["probes"].items()))
    op = result["operator"]
    arm = op.get("arm_resting")
    print(f"operator: arm resting on the table: {'not answered' if arm is None else 'yes' if arm else 'no'}"
          + (f" · note: {op['note']}" if op.get("note") else ""))


def print_focus(result):
    start = result["start_lens"]
    print("starting lens: " + ("not read" if not start else "; ".join(
        f"{e} {v['zoom_level']} zoom {v['zoom']}, focus {v['focus']}" for e, v in start.items())))
    for eye, row in result["eyes"].items():
        sweep = row["sweep"]
        if sweep is None:
            line = "no sweep"
        elif sweep["dry_run"]:
            line = "sweep: dry run (nothing sent)"
        elif sweep["flat"]:
            line = f"sweep: {focus_mod.NO_EFFECT} (kept focus {sweep['start_focus']}; {sweep['points']} points)"
        else:
            line = (f"sweep: peak focus {sweep['peak_focus']} (Laplacian var {sweep['peak_laplacian_var']:.1f} vs "
                    f"{'n/a' if sweep['start_laplacian_var'] is None else format(sweep['start_laplacian_var'], '.1f')} "
                    f"at the start {sweep['start_focus']}), applied {sweep['chosen']}, range {sweep['range']}, "
                    f"{sweep['points']} points" + (", verified" if sweep["verify_ok"] else ", NOT verified"))
        af = row["autofocus"]
        if af:
            line += (f" | Pollen autofocus {af['outcome']}: focus {af['focus_before']} -> {af['focus_after']}, "
                     f"Laplacian var {af['laplacian_before']} -> {af['laplacian_after']}")
        fin = row["finish"]
        if fin:
            line += f" | finish: {fin['choice']}" + ("" if fin["ok"] else " (not confirmed)")
        if row.get("pair_sharpness_ratio") is not None:
            line += f" | pair sharpness after/before x{row['pair_sharpness_ratio']}"
        print(f"{eye:>5}: {line}")
    for p in result["pairs"]:
        print(f"  pair {p['step']:<20} {p['eye']:>5}: Laplacian var {p['laplacian_var']:>9} · Canny "
              f"{p['canny_density']} (region {p['region']})")


def print_gripper(result):
    if not result["readable"]:
        return
    print(f"format_version {result['format_version']} · SDK {result['sdk_version']} · {result['utc_time']} · "
          f"code {result['code_sha']}")
    rng = result["range_deg"]
    print("range found:", "no samples" if rng is None else f"{rng['min']} .. {rng['max']} deg (span {rng['span']})")
    for direction, d in result["by_direction"].items():
        print(f"  {direction} sweep: {d['min_deg']} .. {d['max_deg']} deg ({d['samples']} samples)")
    r = result["reaches_release_deg"]
    print(f"{r['target']:g} deg (the sim's release): " + ("n/a, nothing moved" if r["lowest_deg"] is None else
          f"{'REACHED' if r['reached'] else 'NOT reached'} (lowest {r['lowest_deg']} deg)"))
    oc = result["sdk_open_close"]
    print(f"gripper.open() / close(): {oc.get('outcome', 'unknown')} - {oc.get('note', '')}")
    f = result["force"]
    print(f"force sensor: zero {f['zero']}, {f['samples']} readings" + (
        f", range {f['min']} .. {f['max']}, max |reading - zero| {f.get('max_abs_from_zero')}, rest drift "
        f"{f.get('drift_total')} total / {f.get('drift_per_min')} per min" if f["samples"] else ""))
    print(f"peak |load| {result['peak_abs_load']} · peak temperature {result['peak_temperature_c']} C · "
          f"moves {result['moves']}")
    print("aborts:", "none" if not result["aborts"] else "; ".join(
        f"{a['outcome']} at {a['step'] or 'between steps'}" for a in result["aborts"]))


def analyze_part(bundle, reference, profile_zoom=None):
    """The part analysers (#84) on a returned bundle and its empty-board reference."""
    from reachy_ai.perception import part_perception
    try:
        result = part_perception.analyse(bundle, reference, profile_zoom=profile_zoom)
    except part_perception.PartRefused as exc:
        sys.exit(str(exc))
    return {"kind": "part", **result.to_dict()}


def print_part(result):
    o, d = result["observation"], result["details"]

    def size(m):
        return "not measured" if m is None else f"{m['value']:.1f} +- {m['bound']:.1f} mm"

    print(f"method {d['method']}; measured at zoom {d['measured_at'] or 'none'}; reference "
          f"{d['reference_bundle']['name']} ({d['reference_bundle']['sha256'][:12]})")
    print(f"kind {o['kind']}, orientation {o['orientation']} ({d['shape_reason']})")
    print(f"height {size(o['height_mm'])}; width {size(o['width_mm'])}")
    print(f"top-face hole: {o['hole']['state']}"
          + (f", diameter {size(o['hole']['diameter_mm'])}" if o["hole"]["diameter_mm"] else "")
          + f" ({d['hole']['reason']}; best circle {d['hole']['support']:.0%})")
    colour = d.get("colour")
    if colour is None:
        print("colour: not measured")
    else:
        print(f"colour: {colour['name']} (confidence {colour['confidence']}), CIELAB {colour['lab_median']}, "
              + ("reliable" if colour["reliable"] else "NOT reliable: " + "; ".join(colour["reasons"])))
    raised = [k for k, v in o["sufficiency"].items() if v]
    print("sufficiency:", ", ".join(raised) if raised else "no flag raised")
    for flag, reasons in d["flag_reasons"].items():
        print(f"  {flag}: {'; '.join(reasons)}")


def level_text(value):
    return "silent" if value is None else f"{value:.1f}"


def print_report(manifest, capture, result):
    print(f"{capture['procedure']['name']} v{capture['procedure']['version']} · calibration {capture['calibration_id']}"
          f" · {len(manifest['files'])} files, SHA-256 verified")
    if result["kind"] == "zoom":
        print("starting zoom:", result["start_zoom"] or "unknown (not read in this bundle)")
        if result.get("start_lens"):
            print("starting lens: " + "; ".join(f"{e} zoom {v['zoom']}, focus {v['focus']}"
                                                  for e, v in result["start_lens"].items()))
        for r in result.get("refocus") or []:
            print(f"refocus {r['step']} {r['eye']}: {r['outcome']} (focus {r['start_focus']} -> {r['chosen']}, "
                  f"range {r['range']})")
        print(result["start_match"]["text"])
        if result["restore_status"]:
            print(result["restore_status"])
        for r in result["rows"]:
            print(f"{r['step']:>10} {r['eye']:>5}: zoom {r['level']}  cell pitch "
                  f"{'not found' if r['pitch_px'] is None else str(r['pitch_px']) + ' px'}  "
                  f"x{r['pitch_vs_widest']} vs widest  ({r['found']}/{r['captures']} pairs)")
    elif result["kind"] == "sound":
        print(f"backend: {result['backend'] or 'unknown'} · TTS: {result['tts'] or 'none'} · channel layout: "
              f"{result['channel_layout']}")
        for a in result["answers"].values():
            said = "no answer" if a["heard"] is None else "heard it" if a["heard"] else "NOT HEARD"
            print(f"{a['label']}: {a['outcome'] or 'not run'}, {said}"
                  + (f" ({a['volume_note']})" if a["volume_note"] else ""))
        for sound, c in result["recordings"].items():
            print(f"{sound}: {c['clip']} ({c['takes']} take(s); {c['channels']} ch, {c['rate']} Hz, {c['seconds']} s)")
        print(f"channels found: {result['channels_found']} of {result['channels_expected']}")
        for r in result["rows"]:
            flags = [f for f, on in (("DEAD", r["dead"]), ("CLIPPED", r["clipped"]),
                                     ("tone not heard", r["hears_tone"] is False),
                                     ("carries the tone", r["carries_tone"]),
                                     ("NO TONE on the reference", r["carries_tone"] is False)) if on]
            margin = "n/a" if r["margin_db"] is None else f"{r['margin_db']:+.1f} dB"
            role = "" if result["channel_layout"] == "plain" else f" ({r['role']})"
            print(f"ch{r['channel']}{role}: loopback rms {level_text(r['loopback_rms_dbfs'])} peak "
                  f"{level_text(r['loopback_peak_dbfs'])} dBFS | baseline rms {level_text(r['baseline_rms_dbfs'])} "
                  f"peak {level_text(r['baseline_peak_dbfs'])} dBFS | margin {margin}"
                  + (f" | {', '.join(flags)}" if flags else ""))
    elif result["kind"] == "inventory":
        print_inventory(result)
    elif result["kind"] == "focus":
        print_focus(result)
    elif result["kind"] == "part":
        print_part(result)
    elif result["kind"] == "gripper":
        print_gripper(result)
    elif result["kind"] == "head":
        for r in result["rows"]:
            where = (f"torso {r['centre_torso_m']} m" if "centre_torso_m" in r else r.get("reason", "not placed"))
            where += f" ({r['cells_note']})" if "centre_torso_m" in r and "cells_note" in r else ""
            print(f"{r['step']:>24}: neck {r['neck_deg']} ({r['head_mode'] or 'no command'}) | {where}")
        if result["spread"]:
            s = result["spread"]
            print(f"board centre over {len(result['poses'])} poses: mean {s['mean_torso_m']} m, std {s['std_mm']} mm, "
                  f"range {s['range_mm']} mm, worst {s['max_deviation_mm']} mm at {s['worst_pose']}")
    else:
        print(f"sensitivity: f={result['focal_px']:.0f} px, B={result['baseline_m'] * 1000:.1f} mm "
              f"({result['sensitivity_source']}; analytic, not measured)")
        for r in result["rows"]:
            measured = "no measurement" if r["measured_z_m"] is None else (
                f"measured {r['measured_z_m']:.3f} m  error {r['error_mm']:+.1f} mm  spread {r['spread_mm']} mm  "
                f"= {r['implied_disparity_px']} px of disparity")
            print(f"{r['ruler_m']:.1f} m: {measured} | 1 px = {r['sensitivity_mm_per_px']} mm, 15 mm needs "
                  f"{r['target_needs_disparity_px']} px | {r['verdict']}")
    for info in result.get("notes", []):
        print("info:", info)
    for finding in result.get("findings", []):
        print("NOTE:", finding)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("bundle")
    parser.add_argument("--calibration", default=str(DEFAULT_CALIBRATION), help="depth: stereo profile to analyse with")
    parser.add_argument("--roi", help="depth: x,y,w,h of the target in the right image (default: centred 120 px)")
    parser.add_argument("--focal-px", type=float, help="depth: override the profile's rectified focal length (px)")
    parser.add_argument("--baseline-m", type=float, help="depth: override the profile's baseline (m)")
    parser.add_argument("--reference", help="part: the empty-board run of the same procedure")
    parser.add_argument("--profile-zoom", help="part, robot: the zoom level the lens calibration is valid at")
    parser.add_argument("--json", help="also write the results here")
    args = parser.parse_args()
    manifest, files, capture = load(args.bundle)
    if capture["kind"] == "zoom":
        result = analyze_zoom(capture, files)
    elif capture["kind"] == "sound":
        result = analyze_sound(capture, files)
    elif capture["kind"] == "inventory":
        result = analyze_inventory(capture, files)
    elif capture["kind"] == "gripper":
        result = analyze_gripper(capture, files)
    elif capture["kind"] == "focus":
        result = analyze_focus(capture, files)
    elif capture["kind"] == "part":
        if not args.reference:
            sys.exit("A part presentation needs --reference: the same procedure run with the board empty.")
        result = analyze_part(args.bundle, args.reference, args.profile_zoom)
    else:
        source, sim_lens, where = bundle_geometry(capture, files)
        # --calibration is a robot profile; a sim bundle uses the sim's own geometry.
        depth = (PairDepth("sim", sim_lens) if source == "sim"
                 else PairDepth("robot", calibration=args.calibration))
        print(f"camera geometry: {source}" + (f", {sim_lens} lens" if source == "sim" else
              f", calibration {Path(args.calibration).name}") + f" (from {where})")
        if depth.geometry.error:
            sys.exit(depth.geometry.error)
        if capture["kind"] == "head":
            result = analyze_head(capture, files, depth)
        else:
            roi = tuple(float(v) for v in args.roi.split(",")) if args.roi else None
            result = analyze_depth(capture, files, depth, roi, args.focal_px, args.baseline_m)
    print_report(manifest, capture, result)
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
