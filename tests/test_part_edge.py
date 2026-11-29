"""Outline edge placement (#84, owner 2026-11-28): each outline point at the maximum of the brightness gradient,
sub-pixel, with no fixed level and nothing fitted to a palette."""
import math

import cv2
import numpy as np
import pytest
from scipy.special import erf

from reachy_ai.perception import part_geometry as pg

STEP = 0.25
OFFSETS = np.arange(-pg.CONTOUR_SEARCH_PX, pg.CONTOUR_SEARCH_PX + 0.25, STEP)


def blurred_step(edge: float, sigma: float, low: float, high: float) -> np.ndarray:
    """A step from `high` (inside) to `low` (outside) at `edge`, blurred, sampled on pixels and then interpolated
    along the normal as part_geometry._refine does."""
    pixels = np.arange(-20, 21, dtype=float)
    image = low + (high - low) * 0.5 * (1 - erf((pixels - edge) / (math.sqrt(2) * sigma)))
    return np.interp(OFFSETS, pixels, image).astype(np.float32)


@pytest.mark.parametrize("sigma", [0.7, 1.0, 1.5])
@pytest.mark.parametrize("edge", [-1.0, -0.6, -0.25, 0.0, 0.3, 0.5, 0.9])
def test_the_peak_is_at_the_edge_whatever_its_softness(edge, sigma):
    assert pg._edge_peak(blurred_step(edge, sigma, 0.0, 200.0), OFFSETS, STEP) == pytest.approx(edge, abs=0.1)


def test_the_peak_does_not_depend_on_contrast():
    """A fixed level sits at another point of a dim and a bright edge; the gradient maximum does not."""
    peaks = [pg._edge_peak(blurred_step(0.3, 1.2, low, high), OFFSETS, STEP)
             for low, high in ((0, 40), (0, 200), (30, 90), (5, 255))]
    assert max(peaks) - min(peaks) < 1e-6


def test_no_fall_is_no_edge():
    assert pg._edge_peak(np.full(len(OFFSETS), 50.0, np.float32), OFFSETS, STEP) is None
    rising = blurred_step(0.0, 1.0, 200.0, 0.0)  # brighter outside than inside: not a fall inside to outside
    assert pg._edge_peak(rising, OFFSETS, STEP) is None


CENTRE = (80.3, 79.6)
BOARD = 230
#: Neutral dark, like the black prints, and a pale yellow (a uniformly dimmed grey would be a shadow, by design).
DARK, PALE = (20, 20, 20), (60, 215, 225)


def disc(radius: float, sigma: float, colour: tuple, board: int = BOARD) -> tuple[np.ndarray, np.ndarray]:
    """(empty board, board with a disc of `radius` px at a sub-pixel centre, BGR `colour`), blurred by `sigma`."""
    size, supersample = 160, 8  # area coverage, like a renderer's anti-aliasing
    fine = (np.mgrid[0:size * supersample, 0:size * supersample].astype(float) + 0.5) / supersample - 0.5
    inside = np.hypot(fine[1] - CENTRE[0], fine[0] - CENTRE[1]) <= radius
    cover = inside.reshape(size, supersample, size, supersample).mean(axis=(1, 3))
    planes = [cv2.GaussianBlur(board + (c - board) * cover, (0, 0), sigma) for c in colour]
    current = np.clip(np.round(np.dstack(planes)), 0, 255).astype(np.uint8)
    return np.full((size, size, 3), board, np.uint8), current


def outline_radius(sigma: float, colour: tuple) -> float:
    empty, current = disc(30.0, sigma, colour)
    points = pg.find_silhouette(empty, current, np.ones(empty.shape[:2], bool)).points
    return float(np.median(np.hypot(points[:, 0] - CENTRE[0], points[:, 1] - CENTRE[1])))


@pytest.mark.parametrize("colour", [DARK, PALE], ids=["dark", "pale"])
@pytest.mark.parametrize("sigma", [0.6, 1.0, 1.4, 2.0])
def test_a_discs_outline_is_its_true_radius_soft_or_sharp_dark_or_pale(sigma, colour):
    """The #84 symptom: a softer outline read wider. Each point is now at the gradient's maximum. (A blurred convex
    edge's inflection moves inward by about sigma^2 / 2R: 0.07 px at sigma 2 on R 30.)"""
    assert outline_radius(sigma, colour) == pytest.approx(30.0, abs=0.1)


def test_a_soft_pale_outline_reads_as_a_sharp_dark_one():
    assert abs(outline_radius(0.6, DARK) - outline_radius(2.0, PALE)) < 0.1


def test_the_shadow_zeroing_does_not_move_a_dark_parts_edge():
    """The outer tail of a neutral dark edge looks like dimmed board and is zeroed for the blob; the gradient is
    taken before that, so the edge does not snap out to the cliff the zeroing makes."""
    empty, current = disc(30.0, 2.0, DARK)
    assert pg.shadow_mask(empty, current).any()  # the tail IS zeroed for the blob
    assert outline_radius(2.0, DARK) == pytest.approx(30.0, abs=0.1)


def test_the_edge_method_is_named():
    assert pg.EDGE_METHOD == "gradient-max.v1"
