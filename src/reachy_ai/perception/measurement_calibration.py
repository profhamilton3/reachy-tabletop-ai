"""Measurement calibration for the part analysers (#84): a versioned, per-measurement additive bias.

A calibration file (config/perception/measurement_calibration_sim_v2.yaml) holds one bias in mm for each of
height_mm, width_mm and hole_diameter_mm, fitted on DEVELOPMENT simulator cases only (scripts/
fit_measurement_calibration.py). `part_perception.analyse` subtracts it, before the observation is built, from the
captures whose source is "sim". A robot capture is never corrected: there is no robot calibration file, and the
record says so. The bounds are NOT changed (conservative: the fit removes a mean, not the spread).

The record travels in `details["measurement_calibration"]` (the disposition contract's Observation has no free field
and the simulator vendors it, so it is not changed) and in the part_scene.v1 annex.

A calibration file that is missing or invalid for a sim capture is never skipped silently: the record says
`applied: false` with the error, and nothing is corrected. So is one fitted for another analyser method (its
`analyser.method`): a bias belongs to the method that made the errors. sim_v1 (fitted on silhouette-solid-fit.v1,
half-level edges) is kept in the repository for its hash; the analyser uses sim_v2 (gradient-max edges, #84).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CALIBRATION_DIR = Path(__file__).resolve().parents[3] / "config" / "perception"
SIM_FILE = CALIBRATION_DIR / "measurement_calibration_sim_v2.yaml"
#: Kept for its hash: the file the v1 analyser (half-level edges) was corrected with. Never applied to v2.
SIM_V1_FILE = CALIBRATION_DIR / "measurement_calibration_sim_v1.yaml"
SCHEMA_VERSION = "measurement_calibration.v1"
MEASUREMENTS = ("height_mm", "width_mm", "hole_diameter_mm")
#: A bias this large is a broken fit, not a calibration.
BIAS_LIMIT_MM = 10.0
NO_ROBOT_NOTE = "no robot measurement calibration: values uncorrected"
SHA256 = re.compile(r"^[0-9a-f]{64}$")
TOP_KEYS = ("schema_version", "version", "source", "provisional", "date", "rule", "warning", "analyser", "scenes",
            "bias_mm", "fit", "cases")
FIT_KEYS = ("n", "mean_mm", "median_mm", "sd_mm")


class CalibrationError(ValueError):
    """The calibration file is missing or invalid. The message says why."""


@dataclass(frozen=True)
class Calibration:
    version: str
    source: str
    file: str            # the repository-relative path, never an absolute one
    sha256: str          # of the file's bytes
    bias_mm: dict        # measurement -> mm, subtracted from the measured value
    method: str = ""     # the analyser method it was fitted on (analyser.method)

    def record(self) -> dict:
        return {"applied": True, "file": self.file, "version": self.version, "sha256": self.sha256,
                "source": self.source, "corrections": dict(self.bias_mm),
                "note": ("provisional, fitted on development sim cases; each measured value is reduced by its bias; "
                         "the bounds are unchanged")}


def _fail(where: str, why: str):
    raise CalibrationError(f"{where}: {why}")


def _keys(where: str, data: Any, required: tuple) -> dict:
    if not isinstance(data, dict):
        _fail(where, "expected a mapping")
    unknown = sorted(str(k) for k in set(data) - set(required))
    if unknown:
        _fail(where, f"unknown key(s): {', '.join(unknown)}")
    missing = [k for k in required if k not in data]
    if missing:
        _fail(where, f"missing key(s): {', '.join(missing)}")
    return data


def _number(where: str, value: Any, *, minimum: float | None = None, limit: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or abs(value) == float("inf"):
        _fail(where, f"expected a finite number, got {value!r}")
    if minimum is not None and value < minimum:
        _fail(where, f"expected at least {minimum}, got {value!r}")
    if limit is not None and abs(value) > limit:
        _fail(where, f"|{value!r}| is over {limit}: not a believable bias")
    return float(value)


def _strict_loader():
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    def mapping(loader, node, deep=False):
        keys = [loader.construct_object(key, deep=True) for key, _ in node.value]
        repeated = sorted({str(k) for k in keys if keys.count(k) > 1})
        if repeated:
            raise CalibrationError(f"duplicate key(s): {', '.join(repeated)}")
        return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)

    Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
    return yaml, Loader


def parse(raw: bytes, file: str = SIM_FILE.name) -> Calibration:
    """A calibration from the file's bytes, checked strictly: unknown, missing or repeated keys are refused."""
    yaml, loader = _strict_loader()
    try:
        data = yaml.load(raw.decode("utf-8"), Loader=loader)  # noqa: S506 - a SafeLoader subclass
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise CalibrationError(f"{file}: {exc}") from exc
    where = file
    data = _keys(where, data, TOP_KEYS)
    if data["schema_version"] != SCHEMA_VERSION:
        _fail(where, f"schema_version must be {SCHEMA_VERSION!r}")
    if not isinstance(data["version"], str) or not data["version"]:
        _fail(where, "version must be a non-empty string")
    if data["source"] != "sim":
        _fail(where, "source must be 'sim': this file is a simulator calibration")
    if data["provisional"] is not True:
        _fail(where, "provisional must be true: nothing here was measured on the robot")
    for key in ("date", "rule", "warning"):
        if not isinstance(data[key], str) or not data[key]:
            _fail(where, f"{key} must be a non-empty string")
    analyser = _keys(where + ".analyser", data["analyser"], ("method", "git_commit", "working_tree_dirty"))
    if not isinstance(analyser["method"], str) or not analyser["method"]:
        _fail(where + ".analyser.method", "must be a non-empty string")
    bias = _keys(where + ".bias_mm", data["bias_mm"], MEASUREMENTS)
    fit = _keys(where + ".fit", data["fit"], MEASUREMENTS)
    for name in MEASUREMENTS:
        value = _number(f"{where}.bias_mm.{name}", bias[name], limit=BIAS_LIMIT_MM)
        record = _keys(f"{where}.fit.{name}", fit[name], FIT_KEYS)
        n = record["n"]
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            _fail(f"{where}.fit.{name}.n", f"expected a positive integer, got {n!r}")
        _number(f"{where}.fit.{name}.median_mm", record["median_mm"])
        _number(f"{where}.fit.{name}.sd_mm", record["sd_mm"], minimum=0.0)
        if _number(f"{where}.fit.{name}.mean_mm", record["mean_mm"]) != value:
            _fail(f"{where}.bias_mm.{name}", "must equal the fit's mean (the rule is bias = mean error)")
    cases = data["cases"]
    if not isinstance(cases, list) or not cases:
        _fail(where + ".cases", "expected a non-empty list")
    for index, case in enumerate(cases):
        _keys(f"{where}.cases[{index}]", case, ("case", "part_bundle_sha256"))
        if not isinstance(case["case"], str) or not SHA256.match(str(case["part_bundle_sha256"])):
            _fail(f"{where}.cases[{index}]", "needs a case name and a 64-hex part_bundle_sha256")
    return Calibration(data["version"], data["source"], f"config/perception/{file}", hashlib.sha256(raw).hexdigest(),
                       {name: float(bias[name]) for name in MEASUREMENTS}, analyser["method"])


def load(path: Path | None = None) -> Calibration:
    path = Path(path) if path is not None else SIM_FILE
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CalibrationError(f"{path.name}: {exc.strerror or exc}") from exc
    return parse(raw, path.name)


def not_applied(note: str, source: str | None = None, error: str | None = None) -> dict:
    record = {"applied": False, "file": None, "version": None, "sha256": None, "source": source, "corrections": {},
              "note": note}
    if error is not None:
        record["error"] = error
    return record


def resolve(source: str, *, enabled: bool = True, path: Path | None = None,
            method: str | None = None) -> tuple[Calibration | None, dict]:
    """(the calibration to apply or None, the record of what was done) for a capture of this source. With `method`
    (the analyser's), a file fitted on another method is not applied, and the record says so."""
    if source != "sim":
        return None, not_applied(NO_ROBOT_NOTE, source)
    if not enabled:
        return None, not_applied("measurement calibration switched off for this analysis: values uncorrected",
                                 source)
    try:
        calibration = load(path)
    except CalibrationError as exc:
        return None, not_applied("the sim measurement calibration file is missing or invalid: values uncorrected "
                                 "(not skipped silently)", source, str(exc))
    if method is not None and calibration.method != method:
        return None, not_applied("the sim measurement calibration was fitted for another analyser method: values "
                                 "uncorrected (not skipped silently)", source,
                                 f"{calibration.file} was fitted on {calibration.method!r}; this analyser is "
                                 f"{method!r}")
    return calibration, calibration.record()
