"""Sim measurement calibration (#84; v2 since the gradient-max edges, v1 kept for its hash): the loader, the
correction of sim captures, the robot refusal and the
deterministic offline bundle hash."""
import copy
import hashlib
import json
import time

import pytest
import yaml

from reachy_ai.perception import measurement_calibration as mcal
from reachy_ai.perception import part_perception as pp
from tests.test_part_perception import FIXTURES, case_of, edit_bundle, grader, labels_of, part_zip, reference  # noqa: F401

BIAS = {"height_mm": -1.5, "width_mm": 0.25, "hole_diameter_mm": 0.5}
GOOD = {
    "schema_version": mcal.SCHEMA_VERSION, "version": "sim_test", "source": "sim", "provisional": True,
    "date": "2026-11-28", "rule": "mean error", "warning": "provisional",
    "analyser": {"method": pp.METHOD, "git_commit": "0" * 40, "working_tree_dirty": False},
    "scenes": ["black"], "bias_mm": dict(BIAS),
    "fit": {name: {"n": 4, "mean_mm": value, "median_mm": value, "sd_mm": 0.1} for name, value in BIAS.items()},
    "cases": [{"case": "black/up_221_r2c2", "part_bundle_sha256": "a" * 64}],
}


def dump(doc) -> bytes:
    return yaml.safe_dump(doc, sort_keys=False).encode()


@pytest.fixture()
def good_file(tmp_path):
    path = tmp_path / "cal.yaml"
    path.write_bytes(dump(GOOD))
    return path


def mutated(change) -> bytes:
    doc = copy.deepcopy(GOOD)
    change(doc)
    return dump(doc)


# --- the loader ------------------------------------------------------------------------------------

def test_a_valid_file_loads_with_its_sha256_and_biases(good_file):
    calibration = mcal.load(good_file)
    assert calibration.bias_mm == BIAS and calibration.source == "sim" and calibration.version == "sim_test"
    assert calibration.sha256 == hashlib.sha256(good_file.read_bytes()).hexdigest()
    assert calibration.file == "config/perception/cal.yaml"  # never an absolute path


@pytest.mark.parametrize("change", [
    lambda d: d.update(extra=1),
    lambda d: d.pop("rule"),
    lambda d: d["bias_mm"].pop("width_mm"),
    lambda d: d["bias_mm"].update(depth_mm=0.1),
    lambda d: d["fit"]["height_mm"].update(extra=1),
    lambda d: d.update(source="robot"),
    lambda d: d.update(provisional=False),
    lambda d: d.update(schema_version="measurement_calibration.v2"),
    lambda d: d["bias_mm"].update(height_mm=50.0),
    lambda d: d["bias_mm"].update(height_mm="1.0"),
    lambda d: d["bias_mm"].update(height_mm=-1.4),  # not the fit's mean
    lambda d: d["fit"]["width_mm"].update(n=0),
    lambda d: d["fit"]["width_mm"].update(sd_mm=-1.0),
    lambda d: d.update(cases=[]),
    lambda d: d.update(cases=[{"case": "x", "part_bundle_sha256": "nothex"}]),
    lambda d: d.update(cases=[{"case": "x"}]),
    lambda d: d["analyser"].pop("git_commit"),
    lambda d: d["analyser"].update(method=""),
])
def test_a_bad_file_is_refused(change):
    with pytest.raises(mcal.CalibrationError):
        mcal.parse(mutated(change))


def test_duplicate_keys_unparseable_yaml_and_a_missing_file_are_refused(tmp_path):
    with pytest.raises(mcal.CalibrationError, match="duplicate"):
        mcal.parse(dump(GOOD) + b"version: again\n")
    with pytest.raises(mcal.CalibrationError):
        mcal.parse(b"a: [unclosed")
    with pytest.raises(mcal.CalibrationError):
        mcal.parse(b"- a list\n")
    with pytest.raises(mcal.CalibrationError):
        mcal.load(tmp_path / "missing.yaml")


def test_the_shipped_file_is_valid_provisional_sim_and_records_its_provenance():
    calibration = mcal.load()
    doc = yaml.safe_load(mcal.SIM_FILE.read_text())
    assert calibration.source == "sim" and doc["provisional"] is True and doc["date"] == "2026-11-28"
    assert doc["analyser"]["method"] == pp.METHOD and len(doc["analyser"]["git_commit"]) == 40
    assert doc["scenes"] == ["black", "random2026", "random7"]
    assert not any(c["case"].startswith("family/") for c in doc["cases"])
    assert "NEVER be fitted on a held-out" in doc["warning"]
    assert all(doc["fit"][n]["n"] > 0 for n in mcal.MEASUREMENTS)


def test_resolve_never_corrects_a_robot_capture_and_says_so():
    calibration, record = mcal.resolve("robot")
    assert calibration is None and record["applied"] is False and record["corrections"] == {}
    assert record["note"] == "no robot measurement calibration: values uncorrected"


def test_resolve_records_an_invalid_file_for_a_sim_capture_instead_of_skipping_silently(tmp_path):
    calibration, record = mcal.resolve("sim", path=tmp_path / "missing.yaml")
    assert calibration is None and record["applied"] is False and record["error"]
    assert "not skipped silently" in record["note"] and record["source"] == "sim"
    bad = tmp_path / "bad.yaml"
    bad.write_bytes(mutated(lambda d: d.update(extra=1)))
    assert "unknown key" in mcal.resolve("sim", path=bad)[1]["error"]


#: sim_v1 as committed in 393592e: the file the v1 analyser's corrected numbers were made with. Kept, never edited.
SIM_V1_SHA256 = "313574746da45c7177d9af6777d784ae30d18f8c4a04c4b52bbe56a2d7278c91"


def test_sim_v1_is_kept_unchanged_for_its_hash_and_is_of_the_v1_analyser():
    v1 = mcal.load(mcal.SIM_V1_FILE)
    assert v1.sha256 == SIM_V1_SHA256 and v1.version == "sim_v1" and v1.method == "silhouette-solid-fit.v1"
    assert mcal.SIM_FILE.name == "measurement_calibration_sim_v2.yaml" and mcal.load().version == "sim_v2"


def test_a_file_fitted_for_another_analyser_method_is_not_applied_and_the_record_says_why():
    calibration, record = mcal.resolve("sim", path=mcal.SIM_V1_FILE, method=pp.METHOD)
    assert calibration is None and record["applied"] is False and record["corrections"] == {}
    assert "another analyser method" in record["note"] and "not skipped silently" in record["note"]
    assert "silhouette-solid-fit.v1" in record["error"] and pp.METHOD in record["error"]
    assert mcal.resolve("sim", method=pp.METHOD)[1]["applied"] is True  # the shipped file is of this method


def test_the_analyser_refuses_the_v1_file(reference):  # noqa: F811
    record = pp.analyse(part_zip("black_221"), reference, calibration_file=mcal.SIM_V1_FILE).details[
        "measurement_calibration"]
    assert record["applied"] is False and "another analyser method" in record["note"]


# --- the analysis ----------------------------------------------------------------------------------

def test_a_sim_capture_is_corrected_by_the_bias_and_the_record_says_so(reference, good_file):  # noqa: F811
    raw = pp.analyse(part_zip("black_221"), reference, measurement_calibration=False)
    cal = pp.analyse(part_zip("black_221"), reference, calibration_file=good_file)
    assert raw.details["measurement_calibration"]["applied"] is False
    record = cal.details["measurement_calibration"]
    assert record["applied"] is True and record["source"] == "sim" and record["version"] == "sim_test"
    assert record["sha256"] == hashlib.sha256(good_file.read_bytes()).hexdigest()
    assert record["corrections"] == BIAS and record["file"] == "config/perception/cal.yaml"
    o_raw, o_cal = raw.observation, cal.observation
    assert o_raw.hole.state == "present"
    for name, key in (("height_mm", "height_mm"), ("width_mm", "width_mm")):
        assert getattr(o_cal, name).value == pytest.approx(getattr(o_raw, name).value - BIAS[key], abs=0.011)
        assert getattr(o_cal, name).bound == getattr(o_raw, name).bound  # the bounds are unchanged
    assert o_cal.hole.diameter_mm.value == pytest.approx(o_raw.hole.diameter_mm.value - BIAS["hole_diameter_mm"],
                                                         abs=0.011)
    assert o_cal.hole.diameter_mm.bound == o_raw.hole.diameter_mm.bound
    assert cal.details["hole"]["diameter_mm"] == o_cal.hole.diameter_mm.value
    assert record["uncorrected"]["height_mm"] == o_raw.height_mm.value
    # everything else is untouched
    assert (o_cal.kind, o_cal.orientation, o_cal.sufficiency, o_cal.colour) == (
        o_raw.kind, o_raw.orientation, o_raw.sufficiency, o_raw.colour)
    # the part-scene adapter's solid is corrected the same way
    assert cal.details["solid"]["height_mm"] == pytest.approx(raw.details["solid"]["height_mm"] - BIAS["height_mm"],
                                                              abs=0.011)
    assert cal.details["solid"]["footprint_mm"][1] == pytest.approx(
        raw.details["solid"]["footprint_mm"][1] - BIAS["width_mm"], abs=0.011)


def test_a_hole_diameter_is_corrected_only_when_a_hole_is_present(reference, good_file):  # noqa: F811
    raw = pp.analyse(part_zip("black_120_turned"), reference, measurement_calibration=False)
    cal = pp.analyse(part_zip("black_120_turned"), reference, calibration_file=good_file)
    assert cal.observation.hole.state != "present" and cal.observation.hole.diameter_mm is None
    assert "hole_diameter_mm" not in cal.details["measurement_calibration"]["corrections"]
    assert set(cal.details["measurement_calibration"]["corrections"]) == {"height_mm", "width_mm"}
    assert cal.observation.height_mm.value == pytest.approx(raw.observation.height_mm.value - BIAS["height_mm"],
                                                            abs=0.011)


def test_a_missing_calibration_file_for_a_sim_capture_corrects_nothing_and_records_the_error(reference, tmp_path):  # noqa: F811
    raw = pp.analyse(part_zip("black_221"), reference, measurement_calibration=False)
    cal = pp.analyse(part_zip("black_221"), reference, calibration_file=tmp_path / "missing.yaml")
    record = cal.details["measurement_calibration"]
    assert record["applied"] is False and record["error"] and record["corrections"] == {}
    assert cal.observation == raw.observation


def test_a_robot_source_capture_is_not_corrected_and_the_record_says_so(reference, good_file):  # noqa: F811
    def to_robot(files):
        capture = json.loads(files["capture.json"])
        capture["source"] = "robot"
        files["capture.json"] = json.dumps(capture).encode()

    data = edit_bundle(part_zip("black_221"), to_robot)
    result = pp.analyse(data, reference, calibration_file=good_file)
    record = result.details["measurement_calibration"]
    assert result.details["source"] == "robot"
    assert record["applied"] is False and record["corrections"] == {} and record["source"] == "robot"
    assert record["note"] == "no robot measurement calibration: values uncorrected"


def test_a_part_with_no_upright_measurement_is_not_corrected(reference, good_file):  # noqa: F811
    result = pp.analyse(part_zip("black_220_tilted", orientation="rotated"), reference, calibration_file=good_file)
    assert result.observation.height_mm is None
    assert result.details["measurement_calibration"]["applied"] is False


# --- the deterministic offline bundle --------------------------------------------------------------

def test_two_builds_of_the_same_case_have_the_same_sha256():
    case = case_of("black_221")
    labels = labels_of(case)
    first = grader.bundle(FIXTURES / "black_221", case, labels)
    time.sleep(1.1)  # the old entered_utc stamp moved every second
    second = grader.bundle(FIXTURES / "black_221", case, labels)
    assert hashlib.sha256(first).hexdigest() == hashlib.sha256(second).hexdigest()
    assert pp.load_run(first).sha256 == pp.load_run(second).sha256
