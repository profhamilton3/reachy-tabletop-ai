"""The robust solid fit (#84, owner 2026-11-28): full-precision silhouettes, a height scan after the multi-start, the
joint covariance in the bounds, and no pull toward any nominal size. Offline: the fixtures' renders, no sim.

The full gate (20 noise seeds on the golden fixtures) is scripts/check_fit_noise.py; the noise test here is a short
version of it, so a regression shows in the suite."""
import cv2
import numpy as np
import pytest

from reachy_ai.perception import part_geometry as pg
from reachy_ai.perception import part_perception as pp
from tests.test_part_perception import part_zip


@pytest.fixture(scope="module")
def reference():
    from tests.test_part_perception import EMPTY_LABELS, FIXTURES, case_of, grader
    return pp.load_run(grader.bundle(FIXTURES / "empty", case_of("empty"), EMPTY_LABELS))


@pytest.fixture(scope="module")
def poses(reference):
    """Each eye's board pose at zoom IN, from the fixtures' empty board."""
    shot = reference.at("IN")[0]
    return {eye: pg.fit_board(shot.images[eye], pg.eye_lens("sim", "IN", eye), "sim") for eye in pg.EYES}


def synthetic_views(poses, model, params, jitter_px=0.05, seed=0):
    """The outline a perfect edge finder would give for this solid, in both eyes, twice (two captures), with a
    little sub-pixel jitter on every point."""
    rng = np.random.default_rng(seed)
    views = []
    for _ in range(2):
        for eye in pg.EYES:
            polygon = pg.hull(poses[eye], model, params)
            closed = np.vstack([polygon, polygon[:1]])
            points = np.vstack([np.linspace(a, b, max(int(np.linalg.norm(b - a)), 2), endpoint=False)
                                for a, b in zip(closed[:-1], closed[1:])])
            points = points + rng.normal(0.0, jitter_px, points.shape)
            mask = np.zeros((pg.SIM_SIZE[1], pg.SIM_SIZE[0]), np.uint8)
            cv2.fillConvexPoly(mask, np.round(polygon).astype(np.int32), 1)
            views.append(pg.View(poses[eye], pg.Silhouette(mask.astype(bool), points, 1.0, int(mask.sum()), 0,
                                                           False)))
    return views


def test_the_silhouette_vertices_are_the_full_precision_projections(poses):
    params = [0.003, -0.002, 0.04123, 0.05791]
    projected = poses["left"].project(pg.model_points("cylinder", params))
    polygon = pg.hull(poses["left"], "cylinder", params)
    assert polygon.dtype == np.float64
    # every vertex is one of the projections exactly (no float32 rounding, which made the fit stop short)
    assert all(np.any(np.all(projected == v, axis=1)) for v in polygon)


@pytest.mark.parametrize("model, truth", [
    ("cylinder", {"x": 0.004, "y": -0.003, "d": 0.04130, "h": 0.05790}),    # not a PART size
    ("cylinder", {"x": -0.002, "y": 0.002, "d": 0.03550, "h": 0.03310}),
    ("box", {"x": 0.002, "y": 0.001, "yaw": 0.30, "a": 0.03330, "b": 0.03330, "h": 0.04440}),
])
def test_a_solid_of_any_size_is_measured_as_itself(poses, model, truth):
    """No snapping or bias toward the spec's sizes: off-spec solids come back at their own size."""
    fit = pg.fit_solid(model, synthetic_views(poses, model, [truth[n] for n in pg.MODELS[model]]))
    assert abs(fit.params["h"] - truth["h"]) < 0.0003
    for name in ("d", "a", "b"):
        if name in truth:
            assert abs(fit.params[name] - truth[name]) < 0.0002


def test_the_fit_is_the_lowest_cost_along_the_height_scan(reference):
    views = pp.level_views("IN", pp.load_run(part_zip("black_221")), reference).views()
    fit = pg.fit_solid("cylinder", views)
    assert fit.search["scanned_h_m"][0] < fit.params["h"] < fit.search["scanned_h_m"][1]
    x = np.array([fit.params[n] for n in pg.MODELS["cylinder"]])
    low, high = pg._bounds("cylinder")
    step = np.array([0.01] * 4)
    final_cost = 0.5 * float(np.sum(2 * (np.sqrt(1 + (pg._residuals(x, "cylinder", views) / pg.F_SCALE_PX) ** 2)
                                          - 1))) * pg.F_SCALE_PX ** 2
    assert min(c for c, _ in pg._scan_height("cylinder", views, x, low, high, step)) >= final_cost - 1e-6
    assert fit.covariance.shape == (4, 4)


def test_one_pixel_of_noise_does_not_move_the_height_or_width(reference):
    """A short version of the noise gate: +-1 grey level on every frame, three seeds."""
    data = part_zip("black_221")
    real = cv2.imdecode
    heights, widths = [], []
    for seed in (1, 2, 3):
        rng = np.random.default_rng(seed)

        def noisy(buffer, flags, rng=rng):
            image = real(buffer, flags)
            return np.clip(image.astype(np.int16) + rng.integers(-1, 2, image.shape), 0, 255).astype(np.uint8)

        pp.cv2.imdecode = noisy
        try:
            observation = pp.analyse(data, reference, measurement_calibration=False).observation
        finally:
            pp.cv2.imdecode = real
        heights.append(observation.height_mm.value)
        widths.append(observation.width_mm.value)
    assert np.ptp(heights) <= 0.5 and np.ptp(widths) <= 0.3, (heights, widths)


def test_the_bounds_carry_the_height_width_correlation(reference):
    result = pp.analyse(part_zip("black_221"), reference)
    coupling = result.details["bounds"]["height_width"]
    assert -1.0 <= coupling["correlation"] < 0.0  # a wider, shorter solid explains nearly the same outline
    assert coupling["width_per_height_mm"] < 0.0
    assert coupling["width_2sigma_given_height_mm"] <= result.details["bounds"]["width_parts_mm"]["fit_2sigma"]
