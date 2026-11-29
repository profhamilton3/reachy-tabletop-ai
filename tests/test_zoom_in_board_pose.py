"""The board pose at zoom IN derived from zoom OUT when the grid finder misses the board (owner, 2026-11-29,
#84/#80): the simulator's derived path, the finder's result kept when it works, which path is recorded, and the
refusal on a robot capture until the per-zoom calibration exists (#28 B).

The fixture frames are the board_view renders in tests/fixtures/part_perception/ (see PROVENANCE.md), where the
finder finds the board at both zooms; a miss at IN is made by making the finder raise at the IN lens, so the
analyser takes exactly its own derived path. Offline: no sim, no network, no motion."""
import json
import math

import cv2
import numpy as np
import pytest

from reachy_ai.perception import part_geometry as pg
from reachy_ai.perception import part_perception as pp
from tests.test_part_perception import (
    EMPTY_LABELS,
    FIXTURES,
    PART_HEIGHT_MM,
    assert_height,
    case_of,
    edit_bundle,
    edit_pairs,
    grader,
    part_zip,
)

DERIVED = {"left": pp.POSE_DERIVED, "right": pp.POSE_DERIVED}
FINDER = {"left": pp.POSE_FINDER, "right": pp.POSE_FINDER}


def empty_zip() -> bytes:
    return grader.bundle(FIXTURES / "empty", case_of("empty"), EMPTY_LABELS)


@pytest.fixture
def finder_misses_in(monkeypatch):
    """The grid finder does not find the board at zoom IN (as from every sweep pose on the sim, #41)."""
    real, focal = pg.fit_board, pg.sim_zoom_focal_px("IN")

    def fit_board(image, lens, source):
        if abs(lens.pinhole[0, 0] - focal) < 1e-6:
            raise pg.BoardNotFound(f"the grid finder did not find the board in the {lens.eye} eye (test)")
        return real(image, lens, source)

    monkeypatch.setattr(pg, "fit_board", fit_board)


def image(zoom: str, eye: str):
    return cv2.imread(str(FIXTURES / "empty" / f"{zoom}_{eye}.jpg"), cv2.IMREAD_COLOR)


@pytest.mark.parametrize("eye", ["left", "right"])
def test_the_derived_pose_is_zoom_outs_extrinsics_with_the_in_lens_and_lands_near_the_finders(eye):
    lens_out, lens_in = pg.eye_lens("sim", "OUT", eye), pg.eye_lens("sim", "IN", eye)
    out = pg.fit_board(image("OUT", eye), lens_out, "sim")
    found = pg.fit_board(image("IN", eye), lens_in, "sim")
    derived = pg.board_pose_at_zoom(out, lens_in, "sim")
    assert derived.lens is lens_in and np.array_equal(derived.rvec, out.rvec) and np.array_equal(derived.tvec, out.tvec)
    assert derived.rms_px == pytest.approx(out.rms_px * lens_in.pinhole[0, 0] / lens_out.pinhole[0, 0])
    # within a few mm of the finder's own IN pose, and within a few IN pixels over the taped grid
    assert np.linalg.norm(derived.camera_position() - found.camera_position()) < 0.005
    grid = np.array([(x, y, z) for x in (-0.15, 0.0, 0.15) for y in (-0.15, 0.0, 0.15) for z in (0.0, 0.07)])
    assert np.abs(derived.project(grid) - found.project(grid)).max() < 3.0


def test_the_eyes_are_never_mixed():
    out = pg.fit_board(image("OUT", "left"), pg.eye_lens("sim", "OUT", "left"), "sim")
    with pytest.raises(ValueError):
        pg.board_pose_at_zoom(out, pg.eye_lens("sim", "IN", "right"), "sim")


def test_the_finders_pose_is_kept_when_it_finds_the_board():
    result = pp.analyse(part_zip("black_221"), empty_zip())
    levels = result.details["levels"]
    assert levels["IN"]["board_pose_path"] == FINDER and levels["OUT"]["board_pose_path"] == FINDER
    assert "board_pose_notes" not in levels["IN"] and result.details["measured_at"] == "IN"


@pytest.mark.parametrize("name", ["black_221", "family_210"])
def test_when_the_finder_misses_at_in_the_part_is_measured_at_in_on_the_derived_pose(finder_misses_in, name):
    result = pp.analyse(part_zip(name), empty_zip())
    details, observation = result.details, result.observation
    assert details["levels"]["IN"]["board_pose_path"] == DERIVED
    assert details["levels"]["OUT"]["board_pose_path"] == FINDER
    assert details["levels"]["IN"]["problems"] == []
    assert any("carried over with the zoom IN lens" in n for n in details["levels"]["IN"]["board_pose_notes"])
    assert details["measured_at"] == "IN"
    assert not observation.sufficiency.depth_insufficient
    assert not any("zoom OUT only" in r or "needs zoom IN" in r
                   for reasons in details["flag_reasons"].values() for r in reasons)
    assert_height(observation.height_mm, PART_HEIGHT_MM[case_of(name)["design"][5]])
    truth_hole = "present" if case_of(name)["design"].endswith("1") else "absent"
    assert observation.hole.state == truth_hole


def test_the_derived_path_needs_the_same_head_pose_at_both_zooms(finder_misses_in):
    def change(meta, entry):
        if entry["zoom_level"] == "IN":
            entry["neck_deg"]["neck_yaw"] += 3.0

    reference = edit_pairs(empty_zip(), change)
    result = pp.analyse(part_zip("black_221"), reference)
    problems = " ".join(result.details["levels"]["IN"]["problems"])
    assert result.details["levels"]["IN"]["board_pose_path"] == {}
    assert "shares the head pose of the zoom OUT one" in problems
    assert result.details["measured_at"] == "OUT" and result.observation.sufficiency.depth_insufficient


def test_a_robot_pose_is_never_carried_between_zooms():
    out = pg.fit_board(image("OUT", "left"), pg.eye_lens("sim", "OUT", "left"), "sim")
    with pytest.raises(pg.NoZoomTransfer, match=r"#28 B"):
        pg.board_pose_at_zoom(out, pg.eye_lens("sim", "IN", "left"), "robot")


def as_robot(data: bytes) -> bytes:
    """The bundle as a robot capture: every source field says robot."""
    def change(files):
        capture = json.loads(files["capture.json"])
        capture["source"] = "robot"
        for step in capture["steps"]:
            for entry in step["captures"]:
                meta = json.loads(files[f"{entry['folder']}/pair.json"])
                meta.setdefault("camera_context", {}).setdefault("analysis_profile", {})["source"] = "robot"
                files[f"{entry['folder']}/pair.json"] = json.dumps(meta).encode()
        files["capture.json"] = json.dumps(capture).encode()

    return edit_bundle(data, change)


def test_a_robot_capture_without_a_per_zoom_calibration_reports_depth_insufficient_with_the_reason(monkeypatch):
    """A robot whose saved lens profile is valid at zoom OUT only: the board is found at OUT, there is no IN lens,
    and the IN pose is NOT derived from OUT. The look is measured at OUT and depth_insufficient says why."""
    real = pg.eye_lens

    def eye_lens(source, zoom, eye, sim_lens="distorted", profile_zoom=None):
        if source == "robot" and zoom == profile_zoom:  # stand in for the robot's OUT profile with the sim lens
            return real("sim", zoom, eye, "distorted")
        return real(source, zoom, eye, sim_lens, profile_zoom)

    monkeypatch.setattr(pg, "eye_lens", eye_lens)
    result = pp.analyse(as_robot(part_zip("black_221")), as_robot(empty_zip()), profile_zoom="OUT")
    details, observation = result.details, result.observation
    assert details["source"] == "robot"
    assert details["levels"]["IN"]["board_pose_path"] == {}
    assert details["levels"]["OUT"]["board_pose_path"] == FINDER
    assert details["measured_at"] == "OUT"
    assert observation.sufficiency.depth_insufficient
    reasons = " ".join(details["flag_reasons"]["depth_insufficient"])
    assert "measured at zoom OUT only" in reasons and "no per-zoom calibration yet (#28 B)" in reasons
    assert "robot capture" in reasons
    assert math.isfinite(observation.height_mm.value)  # measured at OUT, never guessed at IN
