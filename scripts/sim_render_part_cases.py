"""Render part-presentation cases with the simulator's own world and renderer, offline (#84).

Run it with the SIMULATOR's Python (the one with MuJoCo), not this project's:

    python3 scripts/sim_render_part_cases.py --sim-repo ../reachy-1-2-sim --out /tmp/part_cases

No server, no Docker, no socket and nothing written to the sim checkout. It uses the server's own classes
(ReachyMujocoServer to compile the world, SimState to place, StereoRenderer with the lens distortion and the zoom
model), the measured calibration and gaze.BOARD_VIEW, so the frames are the ones the live server would send. Each
case gets its frames and a truth.v1 document built by the sim's truth_export. scripts/grade_part_perception.py
turns them into capture bundles, runs the analysers and grades them.

ONLY DEVELOPMENT CASES are rendered. The proposed held-out combinations (config/disposition/split_v0.yaml) are left
out on purpose, so that no analyser threshold is ever set or checked against them:
  - a block with a hole (PART111, PART121) lying down;
  - a tall cylinder (PART220, PART221) under partial occlusion;
  - a short part (PART110, PART111, PART210, PART211) defocused (the blur cases are made by the grader, on tall
    parts only).
The tilted set (a part leaning on an edge, which the owner calls "rotated", 2026-11-28) uses the lying set's
designs, so no holed block is tilted either.

Options added for the #80 re-look and near-miss trials (owner, 2026-11-28):
  --head-pose NAME   render every case from that named head pose (reachy_ai.config.HEAD_PRESETS of THIS project;
                     board_view, the default, is the sim's gaze.BOARD_VIEW). A re-look from the next head pose of the
                     head sweep is this, with the cases placed exactly as for the first look.
  --pool             also render the lab pool pieces (NOT spec parts: pool_box, pool_cyl, red_cube, blue_cylinder,
                     soda_can, foam_block) upright on every square, in two generated scenes: pool_black (each piece
                     matte black, as the PART objects of FWDCenterLabSivaPoolBlack) and pool_family (each piece in the
                     family colour of the spec family its shape and height class would put it in). Development only.
  --variants NAME..  render only these variants (black, family, random<seed>, pool_black, pool_family).
  --sets NAME..      render only these sets; `--sets upright yaw lying occluded` places the cases in the #84
                     grading set's order (the tilted set came later), so its frames are the #84 frames byte for byte.
  --segmentation     also record, per zoom and eye, the render's own ground truth for the part (body-ID segmentation,
                     with the same lens distortion as the pictures): its pixel count, whether it touches the edge of
                     the picture, and, for an occluded case, its pixel count before the occluder was put in front.
                     The pictures are unchanged: segmentation is rendered after the colour image.
"""
import argparse
import base64
import importlib.util
import json
import math
import os
import pathlib
import sys
import tempfile

W, H = 640, 480
DESIGNS = ("110", "111", "120", "121", "210", "211", "220", "221")
CELLS = [f"r{r}c{c}" for r in (1, 2, 3) for c in (1, 2, 3)]
LYING = ("110", "120", "210", "211", "220", "221")     # never a lying holed block (held out)
TILTED = LYING                                         # the same designs, leaning: "rotated" (owner, 2026-11-28)
TILTS_DEG = (30.0, 45.0)
OCCLUDED = ("110", "111", "120", "121", "210", "211")  # never an occluded tall cylinder (held out)
ZOOMS = ("OUT", "IN")
#: The lab pool pieces (piece name, the scene's object id): not spec parts. Sizes are the scene's (pool_box 50.8 mm
#: cube; pool_cyl 45.7 x 71.1 mm; red_cube 60 mm; blue_cylinder 70 x 100 mm; soda_can 66 x 122 mm; foam_block
#: 70 x 70 x 50 mm).
POOL_PIECES = (("pool_box", "pool_box_1"), ("pool_cyl", "pool_cyl_1"), ("red_cube", "red_cube"),
               ("blue_cylinder", "blue_cylinder"), ("soda_can", "soda_can"), ("foam_block", "foam_block"))
POOL_VARIANTS = ("pool_black", "pool_family")
BLACK_RGBA = [0.05, 0.05, 0.05, 1.0]        # FWDCenterLabSivaPoolBlack's PART colour
FAMILY_NAMES = {"11": "yellow", "12": "orange", "21": "blue", "22": "green"}  # as grade_part_perception's
HEIGHT_CLASS_BOUNDARY_M = 0.0476            # spec_v2 height_class_boundary_mm
EDGE_PX = 2                                 # a part pixel this close to the picture's edge: cut off
ROOT = pathlib.Path(__file__).resolve().parents[1]


def head_presets() -> dict:
    """This project's named head poses, read from its config.py by path (the sim's reachy_ai package is first on
    sys.path while rendering, so `import reachy_ai.config` would find the sim's)."""
    spec = importlib.util.spec_from_file_location("tabletop_config", ROOT / "src" / "reachy_ai" / "config.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.HEAD_PRESETS


def pool_cases() -> list:
    """(case name, set, design, placement) for the pool pieces: each upright on every square. Not a spec design."""
    return [(f"pool_{piece}_{cell}", "pool", "other", {"cell": cell, "yaw": 0.0, "object_id": oid, "piece": piece})
            for piece, oid in POOL_PIECES for cell in CELLS]


def pool_scene(variant: str, repo: pathlib.Path, out_dir: pathlib.Path, load_scene) -> pathlib.Path:
    """A generated child scene that recolours only the pool pieces."""
    parent = (repo / "scenes" / ("FWDCenterLabSivaPoolBlack.yaml" if variant == "pool_black"
                                 else "FWDCenterLabSivaPool.yaml")).resolve()
    out_dir = out_dir.resolve()  # both resolved: a relative `extends` must not cross a symlink such as /var
    doc = load_scene(parent)
    objects = {o["id"]: o for o in doc["objects"]}
    lines, names = [], {}
    for _, oid in POOL_PIECES:
        if variant == "pool_black":
            rgba = BLACK_RGBA
        else:  # the family colour of the spec family the piece's shape and height class fall in
            geometry = objects[oid]["geometry"]
            if geometry["kind"] == "cylinder":
                shape, height = "2", geometry["length"]
            else:
                shape, height = "1", geometry["size"][2]
            family = f"{shape}{'2' if height >= HEIGHT_CLASS_BOUNDARY_M else '1'}"
            rgba = objects[f"part{family}0_a"]["material"]["rgba"]
        names[oid] = "black" if variant == "pool_black" else FAMILY_NAMES[family]
        lines.append(f"  - id: {oid}\n    material: {{rgba: {json.dumps([float(v) for v in rgba])}}}\n")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"FWDCenterLabSivaPool_{variant}.yaml"
    path.write_text("# Generated by scripts/sim_render_part_cases.py --pool (reachy-tabletop-ai #80). Not committed.\n"
                    'schema_version: "1.0"\n'
                    f"extends: {os.path.relpath(parent, out_dir)}\n"
                    f"name: FWDCenterLabSivaPool_{variant}\n"
                    "objects:\n" + "".join(lines))
    load_scene(path)
    return path, names


def seg_truth(frames: dict, body: int) -> dict:
    """{eye: {part_px, touches_frame}} from a render_stereo result made with segmentation."""
    import numpy as np
    out = {}
    for camera, frame in frames.items():
        labels = np.frombuffer(base64.b64decode(frame.seg_b64), np.uint16).reshape(frame.height, frame.width)
        part = labels == body
        edge = np.zeros_like(part)
        edge[:EDGE_PX, :] = edge[-EDGE_PX:, :] = edge[:, :EDGE_PX] = edge[:, -EDGE_PX:] = True
        out[camera.split("_")[0]] = {"part_px": int(part.sum()), "touches_frame": bool((part & edge).any())}
    return out


def cases(variant: str) -> list:
    """(case name, set, design, placement) for one colour variant."""
    if variant in POOL_VARIANTS:
        return pool_cases()
    out = [(f"up_{d}_{cell}", "upright", d, {"cell": cell, "yaw": 0.0}) for d in DESIGNS for cell in CELLS]
    out += [(f"yaw_{d}_{int(yaw)}", "yaw", d, {"cell": "r2c2", "yaw": yaw})
            for d in ("110", "111", "120", "121") for yaw in (20.0, 45.0)]
    if variant in ("family", "black"):
        out += [(f"lying_{d}_{int(yaw)}", "lying", d, {"cell": "r2c2", "yaw": yaw, "lying": True})
                for d in LYING for yaw in (0.0, 45.0, 90.0)]
        # tilted: resting on an edge, on no face (#84 owner decision: that is "rotated"); placed, never stepped
        out += [(f"tilted_{d}_{int(tilt)}", "tilted", d, {"cell": "r2c2", "yaw": 0.0, "tilt": tilt})
                for d in TILTED for tilt in TILTS_DEG]
        # a pool cylinder between the robot and the part, hiding some of it
        out += [(f"occluded_{d}_{i}", "occluded", d, {"cell": "r2c2", "yaw": 0.0, "occluder": offset})
                for d in OCCLUDED for i, offset in enumerate(((-0.047, 0.020), (-0.050, -0.012)))]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--sim-repo", type=pathlib.Path, required=True)
    ap.add_argument("--out", type=pathlib.Path, required=True)
    ap.add_argument("--random-seeds", type=int, nargs="*", default=[2026, 7])
    ap.add_argument("--only", help="render only case names containing this")
    ap.add_argument("--head-pose", default="board_view", help="a named head pose of config.HEAD_PRESETS")
    ap.add_argument("--pool", action="store_true", help="also render the pool pieces (pool_black, pool_family)")
    ap.add_argument("--variants", nargs="*", help="render only these variants")
    ap.add_argument("--segmentation", action="store_true", help="record the render's part pixels per zoom and eye")
    ap.add_argument("--sets", nargs="*", help="render only these sets (upright, yaw, lying, tilted, occluded, pool); "
                                              "the others are not placed at all, so the order of the rest is the "
                                              "#84 grading set's when tilted is left out")
    args = ap.parse_args(argv)
    presets = head_presets()
    if args.head_pose not in presets:
        ap.error(f"--head-pose must be one of {', '.join(sorted(presets))}")
    repo, out = args.sim_repo.resolve(), args.out.resolve()
    sys.path[:0] = [str(repo / "native_mujoco"), str(repo / "src"), str(repo / "scripts")]

    import mujoco
    import numpy as np
    import truth_export
    from joint_map import JOINT_TABLE
    from make_part_colour_scene import write_scene
    from renderer import StereoRenderer
    from scene_compiler import interactive_specs, tracked_object_ids
    from scene_io import load_scene
    from server import ReachyMujocoServer, SimState
    from zoom import ZoomLevel, fov_y_for_level

    from calibration import load_calibration
    from reachy_ai.motion import gaze

    work = pathlib.Path(tempfile.mkdtemp())
    os.chdir(work)  # MuJoCo writes its warnings to the working directory
    variants = {"family": repo / "scenes" / "FWDCenterLabSivaPool.yaml",
                "black": repo / "scenes" / "FWDCenterLabSivaPoolBlack.yaml"}
    for seed in args.random_seeds:
        variants[f"random{seed}"] = write_scene(seed, work / "generated")
    pool_colours: dict = {}
    if args.pool:
        for variant in POOL_VARIANTS:
            variants[variant], pool_colours[variant] = pool_scene(variant, repo, work / "generated", load_scene)
    if args.variants is not None:
        variants = {k: v for k, v in variants.items() if k in args.variants}
    calibration = load_calibration(str(repo / "scenes" / "calibration_measured_2026_08_27.yaml"))
    roll, pitch, yaw = presets[args.head_pose]
    pose = {"neck_roll": roll, "neck_pitch": pitch, "neck_yaw": yaw}
    if args.head_pose == "board_view":
        assert pose == {k: float(v) for k, v in gaze.BOARD_VIEW.items()}, (pose, gaze.BOARD_VIEW)

    for variant, scene_path in variants.items():
        doc = load_scene(scene_path)
        server = ReachyMujocoServer(str(repo / "native_mujoco" / "model" / "reachy_1_2.xml"), "127.0.0.1", 0,
                                    scene_path=str(scene_path), calibration=calibration, enable_distortion=True)
        model = server._model
        sim = SimState(model, tracked_ids=tracked_object_ids(doc), interactive_specs=interactive_specs(doc),
                       scene_doc=doc)
        dt = model.opt.timestep

        def step(seconds):
            for _ in range(int(round(seconds / dt))):
                sim.apply_pending()
                sim.control_step(dt)
                mujoco.mj_step(model, sim.data)

        neck = {e.sdk_name: e.mjcf_index for e in JOINT_TABLE if e.sdk_name.startswith("neck")}
        for joint, deg in pose.items():
            sim.controller.set_goal_position(neck[joint], math.radians(deg))
        step(4.0)
        reached = {j: round(math.degrees(float(sim.data.qpos[i])), 3) for j, i in neck.items()}
        renderer = StereoRenderer(model, width=W, height=H, distorters=server._distorters,
                                  enable_seg=args.segmentation)
        materials = {o["id"]: o.get("material", {}).get("rgba") for o in doc["objects"]}

        def body_of(oid):
            return mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, oid)

        def free_pose(oid, position, quat):
            address = model.jnt_qposadr[model.body_jntadr[body_of(oid)]]
            sim.data.qpos[address:address + 7] = [*position, *quat]
            velocity = model.jnt_dofadr[model.body_jntadr[body_of(oid)]]
            sim.data.qvel[velocity:velocity + 6] = 0.0
            mujoco.mj_forward(model, sim.data)

        def truth():
            state = {"type": "state", "scene_revision": "offline", "sim_step": 0, "sim_time_s": 0.0,
                     "objects": [{"object_id": oid, "pos_xyz": [float(v) for v in sim.data.xpos[body_of(oid)]],
                                  "quat_wxyz": [float(v) for v in sim.data.xquat[body_of(oid)]]}
                                 for oid in tracked_object_ids(doc)]}
            return truth_export.build_truth(state, doc, scene_file=pathlib.Path(scene_path).name,
                                            scene_sha256=truth_export.file_sha256(pathlib.Path(scene_path)))

        def set_zoom(zoom: str):
            renderer.set_zoom(fov_y_for_level(ZoomLevel(zoom.lower()), W, H, calibration.left_camera.fov_y_deg))

        def shoot(folder: pathlib.Path, record: dict, body: int | None = None, alone: dict | None = None):
            folder.mkdir(parents=True, exist_ok=True)
            seen = {}
            for zoom in ZOOMS:
                set_zoom(zoom)
                frames = renderer.render_stereo(sim.copy_data())
                for camera, frame in frames.items():
                    (folder / f"{zoom}_{camera.split('_')[0]}.jpg").write_bytes(frame.jpeg_bytes)
                if args.segmentation and body is not None:
                    seen[zoom] = seg_truth(frames, body)
                    for eye, entry in seen[zoom].items():
                        entry["part_px_alone"] = (alone or {}).get(zoom, {}).get(eye, {}).get("part_px",
                                                                                               entry["part_px"])
            record.update(neck_deg=reached, head_pose=args.head_pose, mujoco=mujoco.__version__)
            if seen:
                record["render_truth"] = {"edge_px": EDGE_PX, "by_zoom": seen}
            (folder / "case.json").write_text(json.dumps(record, indent=1) + "\n")

        shoot(out / variant / "_empty", {"variant": variant, "set": "empty"})
        done = 0
        for name, group, design, placement in cases(variant):
            if (args.only and args.only not in name) or (args.sets is not None and group not in args.sets):
                continue
            oid = placement.get("object_id", f"part{design}_a")
            sim.submit_place({"object_id": oid, "cell": placement["cell"], "yaw_deg": placement["yaw"]})
            sim.apply_pending()
            result = sim.drain_place_results()[0]
            assert result["accepted"], (name, result)
            step(0.6)
            if placement.get("lying"):
                from placement import cells_from_scene
                cell = cells_from_scene(doc)[placement["cell"]]
                yaw = math.radians(placement["yaw"]) / 2
                tip = np.array([math.cos(math.pi / 4), math.sin(math.pi / 4), 0.0, 0.0])
                turn = np.array([math.cos(yaw), 0.0, 0.0, math.sin(yaw)])
                quat = np.zeros(4)
                mujoco.mju_mulQuat(quat, turn, tip)
                free_pose(oid, (cell.x, cell.y, cell.top_z + 0.024606), quat)  # not stepped: it would roll
            if placement.get("tilt"):
                from placement import cells_from_scene
                cell = cells_from_scene(doc)[placement["cell"]]
                entry = next(o for o in truth()["objects"] if o["id"] == oid)
                size = entry["size_m"]  # x, y, z extents (a cylinder: diameter, diameter, height)
                tilt = math.radians(placement["tilt"])
                quat = np.array([math.cos(tilt / 2), math.sin(tilt / 2), 0.0, 0.0])  # about the board's x axis
                lowest = size[2] / 2 * math.cos(tilt) + size[1] / 2 * math.sin(tilt)  # an edge on the board
                free_pose(oid, (cell.x, cell.y, cell.top_z + lowest), quat)  # not stepped: it would fall
            used = [oid]
            alone = None
            if placement.get("occluder") and args.segmentation:  # the part's pixels before anything hides it
                alone = {}
                for zoom in ZOOMS:
                    set_zoom(zoom)
                    alone[zoom] = seg_truth(renderer.render_stereo(sim.copy_data()), body_of(oid))
            if placement.get("occluder"):
                body = sim.data.xpos[body_of(oid)]
                dx, dy = placement["occluder"]
                top = next(c for c in truth()["cells"] if c["name"] == "r2c2")["top_z"]
                free_pose("pool_cyl_1", (float(body[0]) + dx, float(body[1]) + dy, top + 0.03555), (1, 0, 0, 0))
                used.append("pool_cyl_1")
            record = {"variant": variant, "set": group, "case": name,
                      "design": "other" if design == "other" else f"PART{design}", "object_id": oid,
                      "placement": placement, "rgba": materials[oid], "truth": truth()}
            if design == "other":  # a pool piece: not a spec part (#80 near-miss set, development only)
                record.update(piece=placement["piece"], spec_part=False, colour_name=pool_colours[variant][oid])
            shoot(out / variant / name, record, body_of(oid), alone)
            for object_id in used:
                sim.placer.stow(object_id)
            step(0.2)
            done += 1
        renderer.close()
        print(f"{variant}: {done} cases", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
