"""#101, #85: the part-scene adapter wired in: scripts/part_scene.py, the viewer's "Add to scene memory" and the part
scene in the decision panel. Offline: sim renders (tests/fixtures), no simulator, no robot."""
import dataclasses
import json
import sys
from pathlib import Path

import pytest

from reachy_ai.perception import procedures as proc
from reachy_ai.perception import scene_contract as sc
from reachy_ai.perception.scene_memory import SceneMemoryStore
from reachy_ai.reasoner import contract as c
from reachy_ai.reasoner.store import DecisionStore
from tests.test_data_capture import viewer
from tests.test_part_perception import (
    EMPTY_LABELS,
    FIXTURES,
    case_of,
    grader,
    labels_of,
    part_zip,
    run_in_viewer,
)
from tests.test_scene_builder import sweep_zip

ROOT = Path(__file__).resolve().parents[1]
SWEEP = ROOT / "tests" / "fixtures" / "sim_head_sweep_v2"
NAMES = ("sweep_yaw_right_5", "sweep_yaw_right_8", "sweep_yaw_left_8", "sweep_roll_right_5", "sweep_roll_left_5")
sys.path.insert(0, str(ROOT / "scripts"))
import part_scene as cli  # noqa: E402


@pytest.fixture(scope="module")
def sweep_bytes():
    return sweep_zip([("head_" + n, SWEEP / n) for n in NAMES])


@pytest.fixture(scope="module")
def reference_bytes():
    return grader.bundle(FIXTURES / "empty", case_of("empty"), EMPTY_LABELS)


# ---------------------------------------------------------------- the CLI

@pytest.fixture()
def files(tmp_path, sweep_bytes, reference_bytes):
    paths = {"part": tmp_path / "part.zip", "reference": tmp_path / "empty.zip", "sweep": tmp_path / "sweep.zip"}
    paths["part"].write_bytes(part_zip("black_221"))
    paths["reference"].write_bytes(reference_bytes)
    paths["sweep"].write_bytes(sweep_bytes)
    return paths


def args_of(files, *more):
    return [str(files["part"]), "--reference", str(files["reference"]), "--head-sweep", str(files["sweep"]),
            "--captured-utc", "2026-11-28T12:00:00Z", *more]


def test_the_cli_writes_a_valid_scene_and_its_annex(files, tmp_path, capsys):
    assert cli.main(args_of(files, "--out", str(tmp_path / "out" / "p1"))) == 0
    scene = sc.loads((tmp_path / "out" / "p1.perceived_scene.json").read_text())
    annex = json.loads((tmp_path / "out" / "p1.part_scene.json").read_text())
    assert (scene.objects[0].kind, scene.objects[0].cell) == ("cylinder", "r2c2")
    assert scene.rig.rig_layout_id == "FWDCenterLabSivaPool" and scene.rig.rig_epoch == 0
    assert annex["schema_version"] == "part_scene.v1" and annex["scene_id"] == scene.scene_id
    assert set(annex) == {"schema_version", "scene_id", "parts"} and annex["parts"][0]["object_index"] == 0
    assert c.Observation.from_dict(annex["parts"][0]["observation"]).kind == "cylinder"
    assert scene.scene_id in capsys.readouterr().err


def test_the_cli_takes_the_rig_fields_and_defaults_the_prefix_to_the_part_name(files, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(args_of(files, "--rig-layout-id", "FWDCenterLabSivaPool", "--mount-id", "m-2", "--rig-epoch", "0",
                            "--out-dir", str(tmp_path / "d"))) == 0
    scene = sc.loads((tmp_path / "d" / "part.perceived_scene.json").read_text())
    assert scene.rig.mount_id == "m-2" and (tmp_path / "d" / "part.part_scene.json").exists()


def test_the_cli_refuses_with_status_2_and_writes_nothing(files, tmp_path, capsys):
    out = str(tmp_path / "x")
    wrong_epoch = cli.main(args_of(files, "--rig-epoch", "1", "--out", out))
    assert wrong_epoch == 0  # sweep and part are both said to be of epoch 1: the CLI cannot tell, the store can
    for name in ("x.perceived_scene.json", "x.part_scene.json"):
        (tmp_path / name).unlink()
    other = {**files, "sweep": files["part"]}  # not a head sweep
    assert cli.main(args_of(other, "--out", out)) == 2
    assert "refused" in capsys.readouterr().err and not (tmp_path / "x.perceived_scene.json").exists()
    files["part"].write_bytes(b"not a bundle")
    assert cli.main(args_of(files, "--out", out)) == 2
    assert cli.main(args_of({**files, "part": tmp_path / "missing.zip"}, "--out", out)) == 2
    assert not (tmp_path / "x.part_scene.json").exists()


# ---------------------------------------------------------------- the viewer

@pytest.fixture()
def sim_viewer(tmp_path, monkeypatch):
    monkeypatch.setattr("reachy_ai.stereo_app.DECISION_STORE_PATH", str(tmp_path / "decisions" / "decisions.sqlite"))
    monkeypatch.setattr("reachy_ai.stereo_app.SCENE_MEMORY_PATH", str(tmp_path / "memory" / "scene_memory.sqlite"))
    return viewer(source="sim", level="ZERO", sim_scene="FWDCenterLabSivaPool"), tmp_path


def analyse_part(client, service, name="black_221"):
    run_in_viewer(client, service, "empty", EMPTY_LABELS)
    assert client.post("/api/stereo/part/reference").status_code == 200
    run_in_viewer(client, service, name, labels_of(case_of(name)))
    result = client.post("/api/stereo/part/analysis")
    assert result.status_code == 200, result.json()
    return result.json()


def test_add_to_scene_memory_needs_the_confirm_the_analysis_the_reference_and_a_head_sweep(sim_viewer, sweep_bytes):
    (service, http), tmp_path = sim_viewer
    memory_path = tmp_path / "memory" / "scene_memory.sqlite"
    with http as client:
        assert client.post("/api/stereo/part/scene", json={"confirm": True}).status_code == 409  # nothing analysed
        analyse_part(client, service)
        assert client.post("/api/stereo/part/scene", json={}).status_code == 409
        refused = client.post("/api/stereo/part/scene", json={"confirm": False})
        assert refused.status_code == 409 and "confirm" in refused.json()["detail"]
        refused = client.post("/api/stereo/part/scene", json={"confirm": True})  # no head sweep kept
        assert refused.status_code == 409 and "head sweep" in refused.json()["detail"]
        assert not memory_path.exists()
        assert client.put("/api/stereo/part/head-sweep", content=b"nope").status_code == 409
        assert client.post("/api/stereo/part/head-sweep").status_code == 409  # the run is a part run, not a sweep
        kept = client.put("/api/stereo/part/head-sweep", content=sweep_bytes)
        assert kept.status_code == 200 and kept.json()["head_sweep"]["poses"] == 5
        client.delete("/api/stereo/part/reference")  # dropping the reference drops the analysis too
        refused = client.post("/api/stereo/part/scene", json={"confirm": True})
        assert refused.status_code == 409 and "Analyse" in refused.json()["detail"]
        assert not memory_path.exists()


def test_add_to_scene_memory_stores_one_sighting_and_decides_on_the_scene(sim_viewer, sweep_bytes):
    (service, http), tmp_path = sim_viewer
    memory_path = tmp_path / "memory" / "scene_memory.sqlite"
    with http as client:
        analysis = analyse_part(client, service)
        kept = client.put("/api/stereo/part/head-sweep", content=sweep_bytes)
        assert kept.status_code == 200
        added = client.post("/api/stereo/part/scene", json={"confirm": True})
        assert added.status_code == 200, added.json()
        stored = added.json()["scene_memory"]["scene"]
        assert stored["cell"] == "r2c2" and stored["sightings"] == 1
        again = client.post("/api/stereo/part/scene", json={"confirm": True})
        assert again.status_code == 409 and stored["scene_id"] in again.json()["detail"]
        assert client.get("/api/stereo/part").json()["scene_memory"]["scene"]["scene_id"] == stored["scene_id"]

        body = {"configuration": "E", "input": {"mode": "part"},
                "case": {"case_id": "case-scene-1", "split": "development", "instance_id": "PART221-A", "lot": "lot-1"}}
        decided = client.post("/api/disposition/decide", json=body)
        assert decided.status_code == 200, decided.json()
        evidence = decided.json()["part_scene"]
        assert evidence["scene_id"] == stored["scene_id"]
        assert any(r["rule_id"] == "PART_SCENE" and stored["scene_id"] in r["text"]
                   for r in decided.json()["decision"]["reasons"])
        directory = Path(evidence["evidence_dir"])
        assert directory.parent == tmp_path / "decisions" / "decisions_evidence"
        scene = sc.loads((directory / "perceived_scene.json").read_text())
        annex = json.loads((directory / "part_scene.json").read_text())
        assert scene.scene_id == annex["scene_id"] == stored["scene_id"]
        with DecisionStore.open(tmp_path / "decisions" / "decisions.sqlite") as opened:
            request, decision = opened.get(decided.json()["decision_id"])
        assert request.observation == c.Observation.from_dict(annex["parts"][0]["observation"])
        assert request.observation.to_dict() == analysis["analysis"]["observation"]
        assert any(r.rule_id == "PART_SCENE" for r in decision.reasons)
    with SceneMemoryStore.open(memory_path, scene.rig) as memory:
        assert len(memory.sightings()) == 1 and memory.scene_document(scene.scene_id) == scene


def test_a_decision_with_no_scene_is_unchanged_and_a_new_look_drops_the_scene(sim_viewer, sweep_bytes):
    (service, http), tmp_path = sim_viewer
    with http as client:
        analyse_part(client, service)
        body = {"configuration": "E", "input": {"mode": "part"},
                "case": {"case_id": "case-plain", "split": "development", "instance_id": "P", "lot": "l"}}
        plain = client.post("/api/disposition/decide", json=body)
        assert plain.status_code == 200 and plain.json()["part_scene"] is None
        assert all(r["rule_id"] != "PART_SCENE" for r in plain.json()["decision"]["reasons"])
        assert not (tmp_path / "decisions" / "decisions_evidence").exists()
        client.put("/api/stereo/part/head-sweep", content=sweep_bytes)
        assert client.post("/api/stereo/part/scene", json={"confirm": True}).status_code == 200
        # another look at the part is another analysis: the old scene is not served for it
        assert client.post("/api/stereo/part/analysis").status_code == 200
        assert client.get("/api/stereo/part").json()["scene_memory"]["scene"] is None
        other = {**body, "case": {**body["case"], "case_id": "case-plain-2"}}
        again = client.post("/api/disposition/decide", json=other)
        assert again.status_code == 200 and again.json()["part_scene"] is None


def test_the_current_head_sweep_run_can_be_kept(sim_viewer, sweep_bytes):
    (service, http), tmp_path = sim_viewer
    with http as client:
        run = proc.CaptureRun(proc.get_procedure("head_sweep"))
        for name in NAMES:
            folder = SWEEP / name
            run.add_capture("head_" + name, json.loads((folder / "pair.json").read_text()),
                            (folder / "left.jpg").read_bytes(), (folder / "right.jpg").read_bytes())
        http.app.state.run = run
        kept = client.post("/api/stereo/part/head-sweep")
        assert kept.status_code == 200 and kept.json()["head_sweep"]["name"] == "current head sweep run"
        assert client.delete("/api/stereo/part/head-sweep").json()["head_sweep"] is None


def test_a_sim_head_sweep_is_refused_without_a_scene_name(tmp_path, monkeypatch, sweep_bytes):
    monkeypatch.setattr("reachy_ai.stereo_app.SCENE_MEMORY_PATH", str(tmp_path / "m.sqlite"))
    monkeypatch.setattr("reachy_ai.stereo_app.DECISION_STORE_PATH", str(tmp_path / "d.sqlite"))
    service, http = viewer(source="sim", level="ZERO")
    with http as client:
        refused = client.put("/api/stereo/part/head-sweep", content=sweep_bytes)
        assert refused.status_code == 409 and "--sim-scene" in refused.json()["detail"]
        assert client.get("/api/stereo/part").json()["head_sweep"] is None


def test_the_kept_sweep_names_its_sim_scene_and_the_rig_carries_it(sim_viewer, sweep_bytes):
    (service, http), tmp_path = sim_viewer
    with http as client:
        kept = client.put("/api/stereo/part/head-sweep", content=sweep_bytes)
        assert kept.status_code == 200
        named = kept.json()["head_sweep"]["sim_scene"]
        assert named["name"] == "FWDCenterLabSivaPool" and named["from"] == "operator (--sim-scene)"
        assert named["sha256"] is None and "reachy-1-2-sim#232" in named["note"]


def test_a_part_scene_remembered_in_one_sim_scene_is_inactive_in_another(sim_viewer, sweep_bytes):
    """#85/#13: an entry from FWDCenterLabSivaPool goes inactive when the rig is FWDCenterLabSivaPoolBlack."""
    (service, http), tmp_path = sim_viewer
    memory_path = tmp_path / "memory" / "scene_memory.sqlite"
    with http as client:
        analyse_part(client, service)
        assert client.put("/api/stereo/part/head-sweep", content=sweep_bytes).status_code == 200
        added = client.post("/api/stereo/part/scene", json={"confirm": True})
        assert added.status_code == 200, added.json()
        assert added.json()["scene_memory"]["scene"]["sightings"] == 1
        rig = http.app.state.part_scene_latest()[0].scene.rig
    assert (rig.scene_name, rig.scene_sha256) == ("FWDCenterLabSivaPool", None)
    with SceneMemoryStore.open(memory_path, rig) as same:
        assert len(same.sightings()) == 1 and same.inactive() == []
    black = dataclasses.replace(rig, scene_name="FWDCenterLabSivaPoolBlack")
    with SceneMemoryStore.open(memory_path, black) as other:
        assert other.sightings() == [] and other.board_pose() is None
        assert other.inactive() and {e.inactive for e in other.inactive()} == {"inactive: rig mismatch (scene_name)"}


def test_the_viewer_refuses_a_sweep_when_the_camera_service_names_another_scene(tmp_path, monkeypatch, sweep_bytes):
    monkeypatch.setattr("reachy_ai.stereo_app.SCENE_MEMORY_PATH", str(tmp_path / "m.sqlite"))
    monkeypatch.setattr("reachy_ai.stereo_app.DECISION_STORE_PATH", str(tmp_path / "d.sqlite"))
    read = []
    monkeypatch.setattr("reachy_ai.perception.part_viewer.sim_scene.read_scene_name",
                        lambda url, timeout_s=2.0: read.append(url) or "FWDCenterLabSivaPoolBlack")
    service, http = viewer(source="sim", level="ZERO", sim_scene="FWDCenterLabSivaPool",
                           sim_panel_url="http://camera.invalid:8080")
    with http as client:
        refused = client.put("/api/stereo/part/head-sweep", content=sweep_bytes)
    assert refused.status_code == 409 and "FWDCenterLabSivaPoolBlack" in refused.json()["detail"]
    assert read == ["http://camera.invalid:8080"]
    assert not (tmp_path / "m.sqlite").exists()

    monkeypatch.setattr("reachy_ai.stereo_app.SCENE_MEMORY_PATH", str(tmp_path / "m.sqlite"))
    monkeypatch.setattr("reachy_ai.stereo_app.DECISION_STORE_PATH", str(tmp_path / "d.sqlite"))
    service, http = viewer(source="robot")
    with http as client:
        refused = client.put("/api/stereo/part/head-sweep", content=sweep_bytes)
        assert refused.status_code == 409 and "sim only" in refused.json()["detail"]
        assert client.post("/api/stereo/part/scene", json={"confirm": True}).status_code == 409
    assert not (tmp_path / "m.sqlite").exists()
