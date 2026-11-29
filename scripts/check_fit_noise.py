"""How far +-1 grey level of noise moves the measured height and width (#84, the robust fit's gate).

    python scripts/check_fit_noise.py [--seeds 20] [--json out.json] [fixture ...]

Offline: the golden part-scene fixtures (tests/fixtures/part_perception; default black_221, black_120_turned and
black_220_tilted), each analysed once clean and once per seed with every pixel of every part frame moved by -1, 0 or
+1 grey level (uniform, numpy seed 1..N), against the clean empty-board reference. That is about the size of the JPEG
decoding differences between platforms, which is what moved the goldens on Linux CI (#109). The measurement
calibration is off (a constant shift; it cannot change a spread).

Gate (owner, 2026-11-28): over 20 seeds, height SD <= 0.5 mm and width SD <= 0.3 mm on each fixture that is measured
(the tilted one is `unknown`, so it has no size). Exit status 1 when a measured fixture fails.
"""
import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from reachy_ai.perception import part_perception as pp  # noqa: E402
from tests import test_part_perception as fixtures  # noqa: E402

HEIGHT_SD_LIMIT_MM = 0.5
WIDTH_SD_LIMIT_MM = 0.3
DEFAULT = ("black_221", "black_120_turned", "black_220_tilted")


def noisy_decoder(seed: int):
    rng = np.random.default_rng(seed)
    real = cv2.imdecode

    def decode(buffer, flags):
        image = real(buffer, flags)
        return np.clip(image.astype(np.int16) + rng.integers(-1, 2, image.shape), 0, 255).astype(np.uint8)

    return decode


def measure(data: bytes, reference, decoder=None) -> tuple:
    real = pp.cv2.imdecode
    if decoder is not None:
        pp.cv2.imdecode = decoder
    try:
        observation = pp.analyse(data, reference, measurement_calibration=False).observation
    finally:
        pp.cv2.imdecode = real
    return (None if observation.height_mm is None else observation.height_mm.value,
            None if observation.width_mm is None else observation.width_mm.value)


def check(name: str, reference, seeds: int) -> dict:
    data = fixtures.part_zip(name)
    clean = measure(data, reference)
    draws = [measure(data, reference, noisy_decoder(seed)) for seed in range(1, seeds + 1)]
    heights = [h for h, _ in draws if h is not None]
    widths = [w for _, w in draws if w is not None]
    out = {"fixture": name, "seeds": seeds, "clean_height_mm": clean[0], "clean_width_mm": clean[1],
           "measured": len(heights)}
    if len(heights) > 1:
        out.update(height_sd_mm=round(float(np.std(heights, ddof=1)), 3), height_range_mm=[min(heights), max(heights)],
                   width_sd_mm=round(float(np.std(widths, ddof=1)), 3), width_range_mm=[min(widths), max(widths)])
        out["passed"] = (len(heights) == seeds and out["height_sd_mm"] <= HEIGHT_SD_LIMIT_MM
                         and out["width_sd_mm"] <= WIDTH_SD_LIMIT_MM)
    else:
        out["passed"] = None if clean[0] is None else False  # never measured: no size to hold steady
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("fixtures", nargs="*", default=list(DEFAULT))
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--json", type=Path)
    args = ap.parse_args(argv)
    reference = pp.load_run(fixtures.grader.bundle(fixtures.FIXTURES / "empty", fixtures.case_of("empty"),
                                                   fixtures.EMPTY_LABELS))
    results = []
    for name in args.fixtures:
        results.append(check(name, reference, args.seeds))
        print(json.dumps(results[-1]), flush=True)
    if args.json:
        args.json.write_text(json.dumps(results, indent=1) + "\n")
    return 1 if any(r["passed"] is False for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
