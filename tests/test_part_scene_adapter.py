"""#101: part-presentation captures to a perceived_scene.v1 document. Offline: sim renders (tests/fixtures), no sim.

Golden documents (tests/fixtures/part_scene/) are compared with an absolute float tolerance: the silhouette fit differs
between platforms (macOS against the Linux CI: 0.25 mm on the board position, 0.03 mm on a bound). 1 mm is well inside
the parts' own bounds (about 5 mm). The free-text
warnings, which quote fitted numbers, are compared by count. REGEN_PART_SCENE_GOLDEN=1 rewrites them."""
import ast
import hashlib
import json
import math
import os
from pathlib import Path

import pytest

from reachy_ai.perception import part_scene_adapter as psa
from reachy_ai.perception import scene_builder as builder
from reachy_ai.perception import scene_contract as sc
from reachy_ai.perception.scene_memory import SceneMemoryStore
from reachy_ai.reasoner import contract as c
from tests.test_part_perception import EMPTY_LABELS, FIXTURES, case_of, grader, part_zip
from tests.test_scene_builder import sweep_zip

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "fixtures" / "part_scene"
SWEEP = ROOT / "tests" / "fixtures" / "sim_head_sweep_v2"
NAMES = ("sweep_yaw_right_5", "sweep_yaw_right_8", "sweep_yaw_left_8", "sweep_roll_right_5", "sweep_roll_left_5")
SWEEP_RIG = sc.RigIdentity(sc.IDENTITY_VERSION, "sim", "FWDCenterLabSivaPool", "october-2026", "sim-offline", "OUT",
                           "sim-offline", 0, "FWDCenterLabSivaPool.yaml")
FIXED = {"captured_utc": "2026-11-28T12:00:00Z", "scene_id": "0123456789abcdef0123456789abcdef",
         "created_utc": "2026-11-28T12:00:00Z", "code": ("abcdef1", False)}
#: absolute: 1 mm in the scene (metres), 1 in the annex (millimetres, Lab); any confidence 0.05
SCENE_ABS, ANNEX_ABS, CONFIDENCE_ABS = 1e-3, 1.0, 0.05


@pytest.fixture(scope="module")
def sweep(tmp_path_factory):
    path = tmp_path_factory.mktemp("sweep") / "sweep.zip"
    path.write_bytes(sweep_zip([("head_" + n, SWEEP / n) for n in NAMES]))
    fit = builder.head_sweep_fit(path)
    assert fit.pose is not None and fit.pose.source == "head_sweep_fit"
    return fit


@pytest.fixture(scope="module")
def reference():
    return grader.bundle(FIXTURES / "empty", case_of("empty"), EMPTY_LABELS)


@pytest.fixture(scope="module")
def built(sweep, reference):
    cache = {}

    def build(name, **changes):
        key = (name, tuple(sorted(changes.items())))
        if key not in cache:
            cache[key] = psa.build_part_scene(part_zip(name), reference, sweep, SWEEP_RIG, rig_epoch=0,
                                              **{**FIXED, **changes})
        return cache[key]

    return build


#: A bundle's bytes carry the time its ground truth was entered, so its SHA-256 changes with every build: the golden
#: comparison masks these (test_one_object_per_part... checks them against the bundle itself).
BUNDLE_HASH_KEYS = ("bundle_sha256", "part_bundle_sha256", "reference_bundle_sha256")


def masked(value):
    if isinstance(value, dict):
        out = {k: ("<bundle>" if k in BUNDLE_HASH_KEYS else len(v) if k == "warnings" else masked(v))
               for k, v in value.items()}
        if isinstance(out.get("bundle"), dict):  # the observation's bundle block
            out["bundle"] = {**out["bundle"], "sha256": "<bundle>"}
        return out
    if isinstance(value, list):
        return [masked(v) for v in value]
    return value


def close(a, b, where="", abs_tol=SCENE_ABS) -> None:
    """Equal JSON values, floats within TOLERANCE."""
    if isinstance(a, float) or isinstance(b, float):
        assert isinstance(a, (int, float)) and isinstance(b, (int, float)), where
        tolerance = CONFIDENCE_ABS if where.endswith("confidence") else abs_tol
        assert math.isclose(a, b, rel_tol=0.0, abs_tol=tolerance), (where, a, b)
    elif isinstance(a, dict):
        assert isinstance(b, dict) and set(a) == set(b), (where, set(a) ^ set(b))
        for key in a:
            close(a[key], b[key], f"{where}.{key}", abs_tol)
    elif isinstance(a, list):
        assert isinstance(b, list) and len(a) == len(b), where
        for i, (x, y) in enumerate(zip(a, b)):
            close(x, y, f"{where}[{i}]", abs_tol)
    else:
        assert a == b, (where, a, b)


@pytest.mark.parametrize("name", ["black_221", "black_120_turned", "black_220_tilted"])
def test_the_golden_scenes_validate_and_are_reproduced(built, name):
    part_scene = built(name)
    scene_text, annex_text = sc.dumps(part_scene.scene), part_scene.dumps_annex()
    if os.environ.get("REGEN_PART_SCENE_GOLDEN") == "1":
        GOLDEN.mkdir(exist_ok=True)
        (GOLDEN / f"{name}.scene.json").write_text(scene_text)
        (GOLDEN / f"{name}.annex.json").write_text(annex_text)
    golden_scene = (GOLDEN / f"{name}.scene.json").read_text()
    assert sc.dumps(sc.loads(golden_scene)) == golden_scene  # the golden document is valid and canonical
    close(masked(json.loads(scene_text)), masked(json.loads(golden_scene)), name)
    close(masked(json.loads(annex_text)), masked(json.loads((GOLDEN / f"{name}.annex.json").read_text())),
          name + " annex", ANNEX_ABS)


def test_one_object_per_part_with_its_cell_kind_size_provenance_and_rig(built, sweep):
    part_scene = built("black_221")
    scene, (record,) = part_scene.scene, part_scene.parts
    (obj,) = scene.objects
    assert (obj.kind, obj.cell, obj.size_source) == ("cylinder", "r2c2", "measured")
    assert [cell.state for cell in scene.cells] == ["empty"] * 4 + ["cylinder"] + ["empty"] * 4
    assert abs(obj.size_m[2] - 0.06985) < 0.006 and abs(obj.size_m[0] - 0.049212) < 0.002
    # it stands on the swept board: its centre is half its height above the board's
    assert abs((obj.centre_m[2] - sweep.pose.position_m[2]) - obj.size_m[2] / 2) < 1e-4
    assert obj.surface_point_m[2] > obj.centre_m[2]
    assert obj.bounds_provisional is True and all(0 < b < 0.02 for b in obj.bounds_m)
    assert all(b >= p for b, p in zip(obj.bounds_m, sweep.pose.bounds_m))
    assert 0.5 < obj.kind_confidence <= 1.0 and obj.quat_wxyz is None
    assert obj.source.bundle_sha256 == record.part_bundle_sha256 == record.observation.bundle.sha256
    assert obj.source.neck_deg == tuple(case_of("black_221")["neck_deg"][n] for n in
                                        ("neck_roll", "neck_pitch", "neck_yaw"))
    assert (scene.rig.zoom_level, scene.rig.rig_epoch, scene.rig.rig_layout_id) == ("IN", 0, "FWDCenterLabSivaPool")
    assert scene.board == sweep.pose and scene.pipeline.depth_method == "silhouette-solid-fit.v1"
    assert any("annex" in w for w in scene.warnings)


def test_the_annex_carries_what_the_scene_has_no_field_for(built):
    part_scene = built("black_221")
    annex = part_scene.annex()
    assert annex["schema_version"] == "part_scene.v1" and annex["scene_id"] == part_scene.scene.scene_id
    (part,) = annex["parts"]
    observation = c.Observation.from_dict(part["observation"])
    assert part["object_index"] == 0 and part["measured_at"] == "IN"
    assert (observation.kind, observation.orientation, observation.hole.state) == ("cylinder", "upright", "present")
    assert observation.height_mm.bound > 0 and observation.colour is not None
    assert part["reference_bundle_sha256"] != part["part_bundle_sha256"]


def test_a_tilted_part_makes_no_object_and_every_cell_unknown(built):
    part_scene = built("black_220_tilted")
    assert part_scene.scene.objects == () and {cell.state for cell in part_scene.scene.cells} == {"unknown"}
    assert part_scene.parts[0].object_index is None and part_scene.parts[0].observation.orientation == "unknown"


def test_a_round_trip_through_scene_memory(built, tmp_path):
    part_scene = built("black_120_turned")
    scene = part_scene.scene
    with SceneMemoryStore.open(tmp_path / "memory.sqlite", scene.rig, create=True) as memory:
        record = memory.add_scene(scene, board_sources=part_scene.board_sources,
                                  board_yaw_bound_deg=part_scene.board_yaw_bound_deg)
        assert record.sightings == 1 and record.board.verdict == "new_candidate"
        assert memory.scene_document(scene.scene_id) == scene
        (sighting,) = memory.sightings()
        assert sighting.object == scene.objects[0] and sighting.object.cell == "r2c2"
    with SceneMemoryStore.open(tmp_path / "memory.sqlite", scene.rig) as memory:  # after a restart
        assert memory.scene_document(scene.scene_id) == scene and len(memory.sightings()) == 1


def test_a_head_sweep_of_another_rig_epoch_is_refused(sweep, reference):
    data = part_zip("black_221")
    with pytest.raises(psa.PartSceneRefused, match="rig epoch 1 but the head sweep is of epoch 0"):
        psa.build_part_scene(data, reference, sweep, SWEEP_RIG, rig_epoch=1, **FIXED)
    later = sc.RigIdentity(**{**SWEEP_RIG.to_dict(), "rig_epoch": 2})
    with pytest.raises(psa.PartSceneRefused, match="the rig moved in between"):
        psa.build_part_scene(data, reference, sweep, later, rig_epoch=0, **FIXED)


def test_other_refusals(sweep, reference):
    data = part_zip("black_221")
    with pytest.raises(psa.PartSceneRefused, match="no board pose"):
        psa.build_part_scene(data, reference, builder.HeadSweepFit(None, ("grid not found",)), SWEEP_RIG,
                             rig_epoch=0, **FIXED)
    other = psa.pp.analyse(part_zip("black_111"), reference)
    with pytest.raises(psa.PartSceneRefused, match="another bundle"):
        psa.build_part_scene(data, reference, sweep, SWEEP_RIG, rig_epoch=0, result=other, **FIXED)
    with pytest.raises(psa.PartSceneRefused, match="receive time"):
        psa.build_part_scene(data, reference, sweep, SWEEP_RIG, rig_epoch=0,
                             **{**FIXED, "captured_utc": None})
    robot = sc.RigIdentity(sc.IDENTITY_VERSION, "robot", "FWDCenterLabMCC", "october-2026", "p@zoom=OUT", "OUT",
                           "0" * 64, 0)
    with pytest.raises(psa.PartSceneRefused, match="sim"):
        psa.build_part_scene(data, reference, sweep, robot, rig_epoch=0, **FIXED)


def test_the_adapter_cannot_command_anything():
    source = (ROOT / "src" / "reachy_ai" / "perception" / "part_scene_adapter.py").read_text()
    imports = [n for n in ast.walk(ast.parse(source)) if isinstance(n, (ast.Import, ast.ImportFrom))]
    modules = {a.name for n in imports if isinstance(n, ast.Import) for a in n.names}
    modules |= {n.module or "" for n in imports if isinstance(n, ast.ImportFrom)}
    assert not [m for m in modules if m.startswith(("reachy_sdk", "reachy_ai.motion", "reachy_ai.stereo_app",
                                                     "reachy_ai.reachy_client"))]


def test_the_provenance_is_the_part_bundle_itself(sweep, reference):
    data = part_zip("black_221")
    part_scene = psa.build_part_scene(data, reference, sweep, SWEEP_RIG, rig_epoch=0, **FIXED)
    (obj,) = part_scene.scene.objects
    assert obj.source.bundle_sha256 == hashlib.sha256(data).hexdigest() == part_scene.parts[0].part_bundle_sha256
    assert part_scene.parts[0].reference_bundle_sha256 == hashlib.sha256(reference).hexdigest()
