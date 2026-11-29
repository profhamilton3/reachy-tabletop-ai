"""Leave-one-scene-out scoring of the sim measurement calibration (#84, owner 2026-11-28): each scene is scored with
a bias fitted on the other three only."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import score_calibration_loso as loso  # noqa: E402

#: a per-scene height error, so a fold's bias shows which scenes it was fitted on
SCENE_HEIGHT_ERROR = {"black": -1.0, "family": -2.0, "random2026": -3.0, "random7": -4.0}


def row(scene: str, case_set: str = "upright", orientation: str = "upright", holed: bool = True) -> dict:
    truth = {"height_mm": 60.0, "width_mm": 40.0, "hole": "present" if holed else "absent", "kind": "cylinder"}
    hole = ({"state": "present", "diameter_mm": {"value": 25.9, "bound": 2.4}} if holed
            else {"state": "absent", "diameter_mm": None})
    observation = {"orientation": orientation, "hole": hole,
                   "height_mm": {"value": 60.0 + SCENE_HEIGHT_ERROR[scene], "bound": 4.0},
                   "width_mm": {"value": 40.3, "bound": 2.3}}
    return {"variant": scene, "set": case_set, "case": f"{case_set}_{scene}", "design": "PART221",
            "truth": truth, "observation": observation, "measurement_calibration": {"applied": False}}


@pytest.fixture()
def rows():
    return [row(s, k) for s in SCENE_HEIGHT_ERROR for k in ("upright", "yaw")] + [row("black", "lying", "lying")]


@pytest.fixture(autouse=True)
def no_policy(monkeypatch):
    monkeypatch.setattr(loso, "decisions", lambda rows, observation_of: {"decided": 0, "of": len(rows),
                                                                         "as_spec": 0})


def test_each_scene_is_scored_with_a_bias_fitted_on_the_other_three_only(rows):
    result = loso.score(rows)
    for held, error in SCENE_HEIGHT_ERROR.items():
        others = [e for s, e in SCENE_HEIGHT_ERROR.items() if s != held]
        assert result[held]["fit_scenes"] == sorted(s for s in SCENE_HEIGHT_ERROR if s != held)
        assert result[held]["loso_bias_mm"]["height_mm"] == pytest.approx(sum(others) / 3, abs=1e-3)
        # the held-out scene's own error is never in its bias, so it is not corrected to zero
        assert result[held]["loso"]["errors"]["height_mm"]["mean"] == pytest.approx(error - sum(others) / 3,
                                                                                    abs=0.01)


def test_only_upright_and_yaw_cases_fit_and_only_upright_measured_parts_are_corrected(rows):
    bias = loso.fit_bias(rows)
    assert bias["height_mm"] == pytest.approx(-2.5)  # the lying row (error -1) is not in the fit
    lying = row("black", "lying", "lying")["observation"]
    assert loso.corrected(lying, bias) == lying
    upright = loso.corrected(row("black")["observation"], bias)
    assert upright["height_mm"]["value"] == pytest.approx(59.0 + 2.5)
    assert upright["hole"]["diameter_mm"]["value"] == pytest.approx(round(25.9 - bias["hole_diameter_mm"], 2))
    solid = row("black", holed=False)["observation"]
    assert loso.corrected(solid, bias)["hole"] == solid["hole"]


def test_the_in_sample_column_uses_the_shipped_bias_unchanged(rows):
    shipped = {"height_mm": -2.0, "width_mm": 0.3, "hole_diameter_mm": 0.5}
    result = loso.score(rows, shipped)
    assert result["random7"]["in_sample"]["errors"]["height_mm"]["mean"] == pytest.approx(-2.0)


def test_rows_graded_with_the_calibration_are_refused(rows):
    rows[0]["measurement_calibration"]["applied"] = True
    with pytest.raises(SystemExit, match="--no-calibration"):
        loso.score(rows)
