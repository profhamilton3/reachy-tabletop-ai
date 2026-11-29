"""The simulator's TRUE camera pose of each eye against the board, per head pose, offline (#84, #80).

Run it with the SIMULATOR's Python (the one with MuJoCo), as scripts/sim_render_part_cases.py:

    python3 scripts/sim_camera_truth.py --sim-repo <sim checkout or archive> --out <file.json> \
        --head-poses board_view sweep_yaw_right_5 sweep_yaw_left_5

It compiles the world exactly as sim_render_part_cases.py does (ReachyMujocoServer with the measured calibration and
the lens distortion), drives the neck to the named pose for the same 4.0 s, and reads each camera's MuJoCo pose. The
pose is written in the analyser's board frame (part_geometry: origin at r2c2's centre on the table top, +X toward
the far row, +Y toward column 1, +Z up) and in OpenCV's camera convention (+Z forward, +Y down), as
X_camera = R X_board + t, with the neck angles reached. A zoom command changes only the cameras' field of view
(renderer.set_zoom sets cam_fovy), so the pose is the same at every zoom.

For grading only (scripts/check_zoom_in_board_pose.py): the analyser never reads it. No server, no Docker, no socket,
nothing written to the sim checkout, no motion of anything but the simulated neck.
"""
import argparse
import importlib.util
import json
import math
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]


def head_presets() -> dict:
    spec = importlib.util.spec_from_file_location("tabletop_config", ROOT / "src" / "reachy_ai" / "config.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.HEAD_PRESETS


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--sim-repo", type=pathlib.Path, required=True)
    ap.add_argument("--out", type=pathlib.Path, required=True)
    ap.add_argument("--scene", default="FWDCenterLabSivaPoolBlack.yaml", help="a scene of the sim's scenes/")
    ap.add_argument("--head-poses", nargs="+", default=["board_view", "sweep_yaw_right_5", "sweep_yaw_left_5"])
    args = ap.parse_args(argv)
    presets = head_presets()
    repo, out = args.sim_repo.resolve(), args.out.resolve()
    sys.path[:0] = [str(repo / "native_mujoco"), str(repo / "src"), str(repo / "scripts")]

    import mujoco
    import numpy as np
    from joint_map import JOINT_TABLE
    from scene_compiler import interactive_specs, tracked_object_ids
    from scene_io import load_scene
    from server import ReachyMujocoServer, SimState

    from calibration import load_calibration

    os.chdir(tempfile.mkdtemp())  # MuJoCo writes its warnings to the working directory
    scene_path = repo / "scenes" / args.scene
    doc = load_scene(scene_path)
    calibration = load_calibration(str(repo / "scenes" / "calibration_measured_2026_08_27.yaml"))
    cells = {c["name"]: c for c in doc.get("cells") or []}
    if not cells:
        from placement import cells_from_scene
        cells = {name: {"x": c.x, "y": c.y, "top_z": c.top_z} for name, c in cells_from_scene(doc).items()}

    def point(name):
        c = cells[name]
        return np.array([c["x"], c["y"], c["top_z"]], float)

    origin = point("r2c2")
    x_axis = point("r3c2") - origin
    y_axis = point("r2c1") - origin
    x_axis, y_axis = x_axis / np.linalg.norm(x_axis), y_axis / np.linalg.norm(y_axis)
    board = np.column_stack([x_axis, y_axis, np.cross(x_axis, y_axis)])  # board axes in the scene frame
    if board[2, 2] < 0.999:
        raise SystemExit(f"the board frame is not level: {board.tolist()}")
    cv_from_mujoco = np.diag([1.0, -1.0, -1.0])  # MuJoCo cameras look along -Z with +Y up

    result = {"sim_repo": str(repo), "scene": args.scene, "mujoco": mujoco.__version__,
              "board_frame": {"origin_scene_m": origin.tolist(), "axes_in_scene": board.tolist()},
              "convention": "X_camera = R X_board + t; OpenCV camera (+Z forward, +Y down); rvec Rodrigues",
              "head_poses": {}}
    for name in args.head_poses:
        server = ReachyMujocoServer(str(repo / "native_mujoco" / "model" / "reachy_1_2.xml"), "127.0.0.1", 0,
                                    scene_path=str(scene_path), calibration=calibration, enable_distortion=True)
        model = server._model
        sim = SimState(model, tracked_ids=tracked_object_ids(doc), interactive_specs=interactive_specs(doc),
                       scene_doc=doc)
        dt = model.opt.timestep
        neck = {e.sdk_name: e.mjcf_index for e in JOINT_TABLE if e.sdk_name.startswith("neck")}
        roll, pitch, yaw = presets[name]
        for joint, deg in {"neck_roll": roll, "neck_pitch": pitch, "neck_yaw": yaw}.items():
            sim.controller.set_goal_position(neck[joint], math.radians(deg))
        for _ in range(int(round(4.0 / dt))):
            sim.apply_pending()
            sim.control_step(dt)
            mujoco.mj_step(model, sim.data)
        mujoco.mj_forward(model, sim.data)
        reached = {j: round(math.degrees(float(sim.data.qpos[i])), 3) for j, i in neck.items()}
        eyes = {}
        for eye in ("left", "right"):
            cid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_CAMERA, f"{eye}_camera")
            centre = np.array(sim.data.cam_xpos[cid], float)
            camera_axes = np.array(sim.data.cam_xmat[cid], float).reshape(3, 3) @ cv_from_mujoco
            rotation = camera_axes.T @ board
            translation = camera_axes.T @ (origin - centre)
            rvec = cv2_rodrigues(rotation)
            eyes[eye] = {"rvec": rvec, "tvec": translation.tolist(),
                         "camera_position_board_m": (board.T @ (centre - origin)).tolist()}
        result["head_poses"][name] = {"neck_deg": reached, "eyes": eyes}
        print(name, reached, flush=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1) + "\n")
    return 0


def cv2_rodrigues(rotation) -> list:
    """A rotation matrix as a Rodrigues vector, without OpenCV (the sim's Python may not have it)."""
    import numpy as np
    angle = math.acos(max(-1.0, min(1.0, (np.trace(rotation) - 1) / 2)))
    if angle < 1e-12:
        return [0.0, 0.0, 0.0]
    if abs(math.pi - angle) < 1e-6:
        axis = np.sqrt(np.maximum((np.diag(rotation) + 1) / 2, 0))
        axis *= np.sign([1, rotation[0, 1] or 1, rotation[0, 2] or 1])
    else:
        axis = np.array([rotation[2, 1] - rotation[1, 2], rotation[0, 2] - rotation[2, 0],
                         rotation[1, 0] - rotation[0, 1]]) / (2 * math.sin(angle))
    return (axis * angle).tolist()


if __name__ == "__main__":
    sys.exit(main())
