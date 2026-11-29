"""The viewer's part-presentation routes (#84): the operator's ground truth, the empty-board reference and the
analysis. They work on the current "Part presentation" capture run. Nothing here moves anything or sends a command.
The reference, the head sweep and the last analysis are held in memory, and the one write is the operator's explicit
"Add to scene memory" (#101, sim only): it builds a perceived_scene.v1 document from the analysed run, the kept
reference and the kept head sweep, and adds it to the SceneMemoryStore at `scene_memory_path`.

The head sweep is the board pose's source. It is kept like the reference: "Keep as head sweep" on the current Head sweep
run (before another run replaces it), or an uploaded head-sweep bundle (PUT the .zip as the request body). Keeping one
records the memory's rig epoch at that time; the part scene is refused if the epoch has gone up since (a new head sweep
is then needed). `app.state.part_scene_latest()` gives the decision panel the scene built for exactly the current
analysis: (PartScene, perceived_scene JSON, part_scene JSON) or None.
"""
from __future__ import annotations

import contextlib
import dataclasses
import tempfile
import threading
from pathlib import Path

from fastapi import Body, HTTPException, Request
from fastapi.responses import Response

from reachy_ai.pair_bundle import BundleTooLarge
from reachy_ai.perception import part_perception as pp
from reachy_ai.perception import part_scene_adapter as adapter
from reachy_ai.perception import scene_builder as builder
from reachy_ai.perception import scene_contract as sc
from reachy_ai.perception import sim_scene_identity as sim_scene
from reachy_ai.perception.procedures import (
    PART_DEFAULT_SPOT,
    PART_DESIGN_CHOICES,
    PART_EMPTY,
    PART_LABELS,
    PART_ORIENTATIONS,
    PART_SPOTS,
    GroundTruthRequired,
    RunLimit,
)
from reachy_ai.perception.scene_memory import SceneMemoryError, SceneMemoryStore

ANALYSIS_NOTE = ("Measured from the pictures only: the ground truth you recorded is never read by the analysers. "
                 "The bounds come from the simulator and are provisional.")


MAX_SWEEP_BYTES = 256 * 1024 * 1024
SCENE_NOTE = ("Adds one sighting to the scene memory (sim only; memory is a prior and never a motion input). The board "
              "pose comes from the kept head sweep.")


def install_part_routes(app, *, current_run, run_lock, versions, profile_zoom, scene_memory_path="scene_memory.sqlite",
                        source="sim", rig_layout_id=adapter.DEFAULT_RIG_LAYOUT_ID,
                        mount_id=builder.DEFAULT_MOUNT_ID, sim_scene_name=None, sim_panel_url=None,
                        scene_reader=None):
    """Mount the routes. `current_run()` gives the capture run (or raises 409), `versions()` the bundle's version
    block, and `profile_zoom()` the zoom level the lens calibration is valid at. A sim head sweep's rig names the sim
    scene (sim_scene_identity.resolve: the operator's `sim_scene_name` and, given `sim_panel_url`, the camera
    service's read-only GET /scene through `scene_reader`); without one the sweep is refused.
    `app.state.part_latest()` gives the decision panel the current run's analysis: (PartResult, bundle name, bundle
    bytes), or None."""
    held = {"reference": None, "analysis": None, "sweep": None, "scene": None}
    busy = threading.Lock()

    def latest():
        """The analysis, only while it is of the CURRENT run as it stands. Once another run is started, the run is
        discarded or another pair is captured, it is not served: an older look must not pass for the present one."""
        if held["analysis"] is None:
            return None
        result, name, data, analysed_run, pairs = held["analysis"]
        try:
            run = current_run()
        except HTTPException:
            return None
        return (result, name, data) if run is analysed_run and run.pair_count() == pairs else None

    app.state.part_latest = latest

    def scene_latest():
        """The part scene made for exactly the analysis `latest()` serves, or None."""
        analysis, built = latest(), held["scene"]
        if analysis is None or built is None or built["bundle_sha256"] != analysis[0].observation.bundle.sha256:
            return None
        return built["part_scene"], built["scene_json"], built["annex_json"]

    app.state.part_scene_latest = scene_latest

    def memory_epoch(rig: sc.RigIdentity) -> int:
        """The scene memory's rig epoch for `rig` now (0 where there is no memory yet)."""
        path = Path(scene_memory_path)
        if not path.exists():
            return 0
        try:
            with SceneMemoryStore.open(path, rig) as memory:
                return memory.rig.rig_epoch
        except SceneMemoryError as exc:
            raise HTTPException(409, str(exc)) from exc

    def keep_sweep(data: bytes, name: str) -> None:
        if source != "sim":
            raise HTTPException(409, "Scene memory is sim only: a robot head sweep has no torso-frame board pose yet")
        try:
            scene = sim_scene.resolve(sim_scene_name, sim_panel_url, scene_reader or sim_scene.read_scene_name)
        except sim_scene.SceneIdentityError as exc:
            raise HTTPException(409, str(exc)) from exc
        try:
            rig = adapter.sweep_rig(data, rig_layout_id=rig_layout_id, mount_id=mount_id, scene_name=scene.name,
                                    scene_sha256=scene.sha256)
        except adapter.PartSceneRefused as exc:
            raise HTTPException(409, str(exc)) from exc
        rig = dataclasses.replace(rig, rig_epoch=memory_epoch(rig))
        with tempfile.TemporaryDirectory() as directory:  # the analyser reads a path; nothing is kept
            path = Path(directory) / "head-sweep.zip"
            path.write_bytes(data)
            try:
                fit = builder.head_sweep_fit(path)
            except builder.SceneRefused as exc:
                raise HTTPException(409, str(exc)) from exc
        if fit.pose is None:
            raise HTTPException(409, "No board pose from this head sweep: " + "; ".join(fit.warnings))
        held["sweep"], held["scene"] = {"fit": fit, "rig": rig, "name": name, "poses": fit.pose.poses_used,
                                        "source": fit.pose.source, "sim_scene": scene.to_dict()}, None

    def view() -> dict:
        reference, analysis, sweep, built = held["reference"], latest(), held["sweep"], held["scene"]
        return {
            "head_sweep": None if sweep is None else {k: sweep[k] for k in ("name", "poses", "source", "sim_scene")},
            "scene_memory": {"path": str(scene_memory_path), "note": SCENE_NOTE,
                             "scene": None if built is None or scene_latest() is None else {
                                 "scene_id": built["part_scene"].scene.scene_id, "cell": built["cell"],
                                 "sightings": built["sightings"]}},
            "designs": list(PART_DESIGN_CHOICES), "orientations": list(PART_ORIENTATIONS),
            "labels": list(PART_LABELS), "spots": list(PART_SPOTS), "default_spot": PART_DEFAULT_SPOT,
            "reference": None if reference is None else {"sha256": reference.sha256, "name": reference.name},
            "analysis": None if analysis is None else {**analysis[0].to_dict(), "note": ANALYSIS_NOTE}}

    def part_run():
        run = current_run()
        if run.procedure.kind != "part":
            raise HTTPException(409, "Choose the Part presentation procedure first")
        return run

    def built_run(name: str) -> tuple:
        """(Run, bytes) of the current part run's bundle as it stands."""
        run = part_run()
        with run_lock:
            try:
                data = run.build_zip(versions())
            except RunLimit as exc:
                raise HTTPException(409, str(exc)) from exc
            except BundleTooLarge as exc:
                raise HTTPException(413, str(exc)) from exc
        try:
            return pp.load_run(data, name), data
        except pp.PartRefused as exc:
            raise HTTPException(409, str(exc)) from exc

    @contextlib.contextmanager
    def one_at_a_time():
        if not busy.acquire(blocking=False):
            raise HTTPException(409, "A part analysis is already running")
        try:
            yield
        finally:
            busy.release()

    @app.get("/api/stereo/part")
    def part_state():
        return view()

    @app.post("/api/stereo/capture-run/ground-truth")
    def ground_truth(design_id: str = Body(embed=True), orientation: str | None = Body(None, embed=True),
                     top_face_visible: bool | None = Body(None, embed=True),
                     observation: str | None = Body(None, embed=True),
                     spot: str = Body(PART_DEFAULT_SPOT, embed=True), instance: str = Body("", embed=True),
                     note: str = Body("", embed=True)):
        """What the operator put on the board, before the first capture. For grading only."""
        run = part_run()
        try:
            with run_lock:
                run.set_ground_truth(design_id=design_id, orientation=orientation,
                                     top_face_visible=top_face_visible, observation=observation, spot=spot,
                                     instance=instance, note=note)
        except GroundTruthRequired as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return run.state()

    @app.post("/api/stereo/part/reference")
    def keep_reference():
        """Keep the current run, captured with the board EMPTY, as the reference part runs are compared with. The
        board must be found in each eye at each zoom."""
        with one_at_a_time():
            run = part_run()
            if run.ground_truth is None or run.ground_truth["design_id"] != PART_EMPTY:
                raise HTTPException(409, "Only a run recorded as the empty board can be the reference")
            loaded, _ = built_run("part-reference.zip")
            problems = pp.reference_problems(loaded, profile_zoom())
            if problems:
                raise HTTPException(409, "Not usable as the reference: " + "; ".join(problems))
            held["reference"], held["analysis"], held["scene"] = loaded, None, None
        return view()

    @app.delete("/api/stereo/part/reference")
    def drop_reference():
        held["reference"], held["analysis"], held["scene"] = None, None, None
        return view()

    @app.post("/api/stereo/part/head-sweep")
    def keep_head_sweep():
        """Keep the current run, a Head sweep, as the session's head sweep (the board pose for part scenes)."""
        run = current_run()
        if run.procedure.kind != "head":
            raise HTTPException(409, "Choose the Head sweep procedure first (or upload a head-sweep bundle)")
        with run_lock:
            try:
                data = run.build_zip(versions())
            except RunLimit as exc:
                raise HTTPException(409, str(exc)) from exc
            except BundleTooLarge as exc:
                raise HTTPException(413, str(exc)) from exc
        keep_sweep(data, "current head sweep run")
        return view()

    @app.put("/api/stereo/part/head-sweep")
    async def upload_head_sweep(request: Request):
        """Keep an uploaded head-sweep bundle (the .zip as the request body) as the session's head sweep."""
        data = await request.body()
        if not data or len(data) > MAX_SWEEP_BYTES:
            raise HTTPException(413 if data else 422, "Send a head-sweep bundle .zip as the request body")
        keep_sweep(bytes(data), "uploaded head sweep")
        return view()

    @app.delete("/api/stereo/part/head-sweep")
    def drop_head_sweep():
        held["sweep"], held["scene"] = None, None
        return view()

    @app.post("/api/stereo/part/scene")
    def add_to_scene_memory(confirm: bool = Body(False, embed=True)):
        """Build the part scene of the current analysis and add it to the scene memory. Needs the operator's confirm."""
        if not confirm:
            raise HTTPException(409, "Tick the confirm box: this writes to the scene memory")
        if source != "sim":
            raise HTTPException(409, "Scene memory is sim only")
        with one_at_a_time():
            analysis = latest()
            if analysis is None:
                raise HTTPException(409, "Analyse the current Part presentation run first")
            if held["reference"] is None:
                raise HTTPException(409, "No empty-board reference kept")
            sweep = held["sweep"]
            if sweep is None:
                raise HTTPException(409, "No head sweep kept: run the Head sweep procedure and keep it (or upload "
                                         "a head-sweep bundle)")
            result, _, data = analysis
            built = held["scene"]
            if built is not None and built["bundle_sha256"] == result.observation.bundle.sha256:
                raise HTTPException(409, "This analysis is already in the scene memory as "
                                         + built["part_scene"].scene.scene_id)
            path = Path(scene_memory_path)
            try:
                with SceneMemoryStore.open(path, sweep["rig"], create=True) as memory:
                    epoch = memory.rig.rig_epoch
                part_scene = adapter.build_part_scene(data, held["reference"], sweep["fit"], sweep["rig"],
                                                      rig_epoch=epoch, result=result)
                with SceneMemoryStore.open(path, part_scene.scene.rig, create=True) as memory:
                    memory.add_scene(part_scene.scene, board_sources=part_scene.board_sources,
                                     board_yaw_bound_deg=part_scene.board_yaw_bound_deg)
                    sightings = len(memory.sightings())
            except (adapter.PartSceneRefused, SceneMemoryError, sc.SceneContractError) as exc:
                raise HTTPException(409, str(exc)) from exc
            objects = part_scene.scene.objects
            held["scene"] = {"part_scene": part_scene, "bundle_sha256": result.observation.bundle.sha256,
                             "scene_json": sc.dumps(part_scene.scene), "annex_json": part_scene.dumps_annex(),
                             "cell": objects[0].cell if objects else None, "sightings": sightings}
        return view()

    @app.post("/api/stereo/part/analysis")
    def analyse_part():
        """Analyse the current part run against the reference. Takes a few seconds; reads frames already held."""
        with one_at_a_time():
            run = part_run()
            if held["reference"] is None:
                raise HTTPException(409, "No empty-board reference yet: run the procedure with the board empty and "
                                         "keep it as the reference")
            if run.ground_truth is not None and run.ground_truth["design_id"] == PART_EMPTY:
                raise HTTPException(409, "This run is recorded as the empty board: there is no part to analyse")
            held["analysis"], held["scene"] = None, None
            pairs = run.pair_count()
            loaded, data = built_run("part.zip")
            name = f"reachy-capture-part_presentation-{loaded.sha256[:8]}.zip"
            try:
                result = pp.analyse(loaded, held["reference"], bundle_path=name, profile_zoom=profile_zoom())
            except pp.PartRefused as exc:
                raise HTTPException(409, str(exc)) from exc
            held["analysis"] = (result, name, data, run, pairs)
        return view()

    @app.get("/api/stereo/part/analysis/bundle.zip")
    def analysed_bundle():
        """Exactly the bytes the observation's SHA-256 names."""
        analysis = latest()
        if analysis is None:
            raise HTTPException(404, "The current run has not been analysed")
        _, name, data = analysis
        return Response(data, media_type="application/zip", headers={
            "Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{name}"'})
