"""Reachy v1 stereo acquisition, shared by all browser consumers. Camera, neck and r_gripper only, never arms.

The SDK owns its camera streaming threads. A single child process contains that
connection so its blocking startup/first-frame calls can be stopped on timeout.
No arm or robot-service command is issued here. Four commands exist, all requested
only by a data-capture procedure after the operator's explicit confirm, all run in the child
process that owns the connection, one at a time (bounded queues of 1). The zoom queue also carries two
read-only requests: the Robot inventory's (#62: robot_inventory.sdk_inventory) and the pre-capture health check
(health.precapture.check) that every capture procedure runs when it starts. Both only read:

- a camera zoom level (camera_zoom.ZoomSetter): dry-run (logged only) unless the viewer is started
  with --allow-zoom-commands;
- the raw lens commands of the Focus check (#77: camera_zoom.LensCommander: set focus, set zoom, zoom_homing,
  Pollen's autofocus; reads are always allowed): the same queue and the same dry-run rule as the zoom level.
  They are requested one at a time by a procedure after the operator's confirm, never from a per-frame loop;
- a named head pose, a Stop (hold the present position) and a smooth release
  (motion.primitives, behind safety.head_gate_check): dry-run unless REACHY_ENABLE_MOTION=true AND
  the viewer is started with --allow-head-motion. Owner decision 2026-10-20: "Neck motion is
  required for vision data capture. Capture procedures may articulate the head through the neck for
  viewing and perception. Arm motion stays forbidden in capture procedures."
- a gripper read, a bounded r_gripper move and a release (motion.primitives, behind
  safety.gripper_gate_check; #27 Part A): dry-run unless REACHY_ENABLE_MOTION=true AND the viewer is
  started with --allow-gripper-motion. Owner decision 2026-10-22: "Gripper-only motion is allowed in
  capture procedures for gripper calibration: only `r_gripper` is powered, the arm stays at REST, every
  move needs a confirm and passes a gripper gate (travel limits, low speed and torque, a force-limited
  close, `REACHY_ENABLE_MOTION`), and the gripper returns to compliant at the end."
"""

import argparse
import copy
import logging
import multiprocessing as mp
import os
import queue
import signal
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any

import cv2
import numpy as np

from reachy_ai.config import PRECAPTURE_MAX_CLOCK_OFFSET_S

LOG = logging.getLogger(__name__)
EYES = ("left", "right")
OBSERVATION_QUEUE = 4  # frames and head readbacks in flight; the newest are kept
ZOOM_QUEUE = HEAD_QUEUE = GRIPPER_QUEUE = 1  # commands in flight to the SDK process; a second one is refused
INVENTORY_TIMEOUT_S = 90.0  # the inventory's reads are bounded one by one (robot_inventory.READ_TIMEOUT_S)
HEALTH_TIMEOUT_S = 60.0  # the health check's reads are bounded one by one (config.PRECAPTURE_READ_TIMEOUT_S)


class CommandBusy(RuntimeError):
    """A zoom or head command (or an inventory request) is already pending or running."""


@dataclass(frozen=True)
class StereoSettings:
    source: str = "sim"
    robot_host: str = "localhost"
    sdk_port: int = 50051
    camera_port: int = 50051
    fps: float = 15
    preview_width: int = 640
    stale_seconds: float = 2
    restart_seconds: float = 12
    max_pair_skew_ms: float = 250
    zoom_commands: bool = False  # False: a requested zoom or lens (focus) change is only logged (dry-run)
    max_clock_offset_s: float = PRECAPTURE_MAX_CLOCK_OFFSET_S  # pre-capture health check: robot vs workstation
    focus_settle_s: float = 1.0  # Focus check: wait this long after a lens command before frames are measured
    head_motion: bool = False    # False: a head move is only logged; True still needs REACHY_ENABLE_MOTION
    gripper_motion: bool = False  # False: a gripper move is only logged; True still needs REACHY_ENABLE_MOTION
    t3_history_dir: str = "outputs/t3_history"  # T3-Analysis appends one JSON line per confirmed board here
    sim_scene: str | None = None      # sim: the scene the operator selected (the simulator was launched with)
    sim_panel_url: str | None = None  # sim: the camera service, read for its scene name (GET /scene) when given

    def __post_init__(self):
        if self.source not in ("sim", "robot") or not self.robot_host:
            raise ValueError("Choose sim or robot and provide a robot host")
        if not 1 <= self.fps <= 30 or not 160 <= self.preview_width <= 1920:
            raise ValueError("Preview FPS must be 1–30 and width 160–1920")
        if not 0 <= self.focus_settle_s <= 30:
            raise ValueError("Focus settle delay must be 0-30 seconds")
        if not 0 < self.max_clock_offset_s <= 600:
            raise ValueError("The clock offset limit must be above 0 and at most 600 seconds")
        if not 0 < self.stale_seconds < self.restart_seconds or self.max_pair_skew_ms <= 0:
            raise ValueError("Require positive skew and 0 < stale interval < restart interval")
        if self.source == "robot" and (self.sim_scene or self.sim_panel_url):
            raise ValueError("--sim-scene and --sim-panel-url are for the simulator only")


def _utc_ns(unix_ns: int) -> str:
    seconds, nanos = divmod(unix_ns, 1_000_000_000)
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)) + f".{nanos // 1000:06d}Z"


def _source(message):
    """The observation stream a frame or head message belongs to."""
    return message.get("eye") or message["kind"]


class _LatestObservations:
    """Producer side of the bounded observation queue: when it is full, discard
    the OLDEST message so the queue always holds the newest. Counts discards per
    source and stamps the running counts on every message it sends."""

    def __init__(self, messages, discard_wait=0.1):
        self.messages = messages
        self.discard_wait = discard_wait
        self.lock = threading.Lock()
        self.dropped: dict[str, int] = {}

    def publish(self, message):
        with self.lock:
            message["dropped"] = dict(self.dropped)
            try:
                self.messages.put_nowait(message)
                return
            except queue.Full:
                pass
            try:
                # Bounded wait: an mp.Queue reports full before its feeder thread
                # has flushed the oldest item. Only reached while the consumer stalls.
                old = self.messages.get(timeout=self.discard_wait)
                self.dropped[_source(old)] = self.dropped.get(_source(old), 0) + 1
            except queue.Empty:
                pass  # The consumer took it meanwhile.
            message["dropped"] = dict(self.dropped)
            try:
                self.messages.put_nowait(message)
            except queue.Full:
                self.dropped[_source(message)] = self.dropped.get(_source(message), 0) + 1


def _sdk_worker(settings: StereoSettings, messages, control, stop, commands=None, head=None, gripper=None):
    """Reuse the notebooks' ReachySDK + last_frame path, once per application.

    Frames and head readbacks go to the bounded `messages` queue, newest kept.
    Ready, error and diagnostics messages go to `control`, which is unbounded:
    they are few, and a failure report must never be dropped. `commands` carries explicit
    zoom requests from a data-capture procedure, and the Robot inventory's read-only request; `head` is
    (requests, halt): head moves and releases, and the Stop event; `gripper` is the same for the gripper (a
    Stop releases it). Results come back on `control`.
    """
    # Ctrl+C belongs to the web-server parent, which disposes this worker.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    observe = _LatestObservations(messages).publish  # A slow consumer must never block SDK acquisition.

    def publish(message):
        control.put_nowait(message)

    # The SDK reports lost streams through background-thread exceptions.
    # Keep the useful failure type without dumping gRPC endpoint addresses.
    def thread_error(args):
        publish({"kind": "error", "error": args.exc_type.__name__})

    threading.excepthook = thread_error

    try:
        from reachy_ai.sdk_compat import fix_command_poll

        # Before the SDK is constructed: 0.7.0 leaks pending waits on every command push (#23).
        command_poll_fixed = fix_command_poll()
        LOG.info("reachy_sdk command-poll fix applied=%s", command_poll_fixed)

        from reachy_sdk import ReachySDK

        robot = ReachySDK(
            host=settings.robot_host, sdk_port=settings.sdk_port,
            camera_port=settings.camera_port,
        )
    except Exception as exc:
        publish({"kind": "error", "error": type(exc).__name__})
        return
    publish({"kind": "ready", "sdk_version": version("reachy-sdk")})
    publish({"kind": "diagnostics", "section": "command_poll_fix", "values": {"applied": command_poll_fixed}})

    def read_eye(eye):
        camera = getattr(robot, f"{eye}_camera", None)
        if camera is None:
            publish({"kind": "error", "eye": eye, "error": "CameraUnavailable"})
            return
        previous = None
        sequence = 0
        while not stop.is_set():
            try:
                frame = camera.last_frame
                # SDK 0.7 replaces the ndarray for each decoded stream message.
                # Re-reading the same cached object must NOT refresh its age.
                if frame is not previous and frame is not None and frame.size:
                    previous = frame
                    sequence += 1
                    observe({"kind": "frame", "eye": eye, "sequence": sequence,
                             "observed_ns": time.monotonic_ns(), "pixels": frame.copy()})
            except Exception as exc:
                publish({"kind": "error", "eye": eye, "error": type(exc).__name__})
                return
            stop.wait(1 / settings.fps)

    def lens_diagnostics(eye):
        # These are optional reads, off the frame path. A stuck read cannot
        # prevent viewing; the containing process is disposable on shutdown.
        values = {}
        for name in ("zoom_level", "zoom", "focus"):
            try:
                value = getattr(getattr(robot, f"{eye}_camera"), name)
                values[name] = getattr(value, "name", value)
            except Exception as exc:
                values[name] = None
                values[f"{name}_error"] = type(exc).__name__
            publish({"kind": "diagnostics", "section": eye, "values": dict(values)})

    def head_diagnostics():
        # Lens reads can block in the SDK. Keep pose readbacks independent.
        first = True
        while not stop.is_set():
            head = {}
            read_started = time.monotonic_ns()
            for name in ("neck_roll", "neck_pitch", "neck_yaw"):
                try:
                    joint = getattr(robot.head.joints, name)
                    head[name] = {"present_deg": float(joint.present_position),
                                  "goal_deg": float(joint.goal_position), "compliant": bool(joint.compliant)}
                except Exception as exc:
                    head[name] = {"error": type(exc).__name__}
            if first:
                publish({"kind": "diagnostics", "section": "head_at_connection", "values": head})
                first = False
            observe({"kind": "head", "values": head, "observed_ns": read_started})
            stop.wait(.2)

    def zoom_commands():
        from reachy_ai.camera_zoom import LensCommander, ZoomSetter
        setter = ZoomSetter(robot, dry_run=not settings.zoom_commands)
        lens = LensCommander(robot, dry_run=not settings.zoom_commands, settle_s=settings.focus_settle_s)
        last_health = [None]  # the previous health report on this connection: its frame digests
        while not stop.is_set():
            try:
                request = commands.get(timeout=0.2)
            except queue.Empty:
                continue
            if request.get("kind") == "inventory":
                publish(_inventory_result(robot, settings, request))
                continue
            if request.get("kind") == "health":
                publish(_health_result(robot, settings, request, last_health))
                continue
            if request.get("kind") == "lens":
                publish(_lens_result(lens, request))
                continue
            try:
                records = setter.set_both(request["level"])
            except Exception as exc:  # noqa: BLE001 - report the type only
                publish({"kind": "zoom_result", "id": request["id"], "error": type(exc).__name__,
                         "finished_ns": time.monotonic_ns()})
                continue
            publish({"kind": "zoom_result", "id": request["id"], "dry_run": setter.dry_run, "records": records,
                     "finished_ns": time.monotonic_ns()})

    def head_commands():
        # The only thread that commands the neck. Stop is an event, so it reaches a running move.
        from reachy_ai.motion import primitives
        requests, halt = head
        from reachy_ai import config
        live = settings.head_motion  # primitives also require REACHY_ENABLE_MOTION and a passed gate
        # IK only, nothing moves; done here so it is settled before the first command is read.
        check = primitives.neck_sign_check(robot)
        if settings.source == "sim" and check.get("ik_failed"):
            check = {"result": "skipped (sim)", "detail": "the simulator has no head IK: " + check["detail"]}
        publish({"kind": "diagnostics", "section": "neck_sign_check",
                 "values": {"result": check["result"], "detail": check["detail"]}})
        refusal = f"neck sign check failed: {check['detail']}" if check["result"] == "failed" else None
        while not stop.is_set():
            if halt.is_set():
                record = primitives.hold_head(robot, allow_live=live)
                halt.clear()
                publish({"kind": "head_result", "id": "stop", "record": record, "finished_ns": time.monotonic_ns()})
                continue
            try:
                request = requests.get(timeout=0.1)
            except queue.Empty:
                continue
            if refusal and live and config.REACHY_ENABLE_MOTION:  # Stop (above) still works
                LOG.warning("HEAD %s refused: %s", request["action"].upper(), refusal)
                record = {"action": request["action"], "preset": request.get("preset"), "mode": "dry-run",
                          "outcome": "refused", "gate_failures": [refusal],
                          "gate": {"passed": False, "failures": [refusal]}, "readback_deg": None}
                publish({"kind": "head_result", "id": request["id"], "record": record,
                         "finished_ns": time.monotonic_ns()})
                continue
            try:
                if request["action"] == "move":
                    record = primitives.look_at_preset(robot, request["preset"], operator_approved=request["approved"],
                                                       allow_live=live, stop_event=halt)
                else:
                    record = primitives.release_head(robot, operator_approved=request["approved"], allow_live=live)
            except Exception as exc:  # noqa: BLE001 - report the type only
                record = {"action": request["action"], "preset": request.get("preset"), "outcome": "error",
                          "error": type(exc).__name__}
            publish({"kind": "head_result", "id": request["id"], "record": record, "finished_ns": time.monotonic_ns()})

    def gripper_commands():
        # The only thread that powers or commands r_gripper. Stop is an event, so it reaches a running move.
        from reachy_ai.motion import primitives
        requests, halt = gripper
        live = settings.gripper_motion  # primitives also require REACHY_ENABLE_MOTION and a passed gate
        while not stop.is_set():
            if halt.is_set():
                record = {**primitives.gripper_release(robot, allow_live=live, reason="stop"), "action": "stop"}
                halt.clear()
                publish({"kind": "gripper_result", "id": "stop", "record": record,
                         "finished_ns": time.monotonic_ns()})
                continue
            try:
                request = requests.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                if request["action"] == "read":
                    record = {"action": "read", "mode": "read-only", "outcome": "read",
                              "readback": primitives.gripper_read(robot)}
                elif request["action"] == "move":
                    record = primitives.gripper_step(
                        robot, request["target_deg"], request["speed_limit"], request["torque_limit"],
                        operator_approved=request["approved"], allow_live=live, force_zero=request.get("force_zero"),
                        stop_event=halt)
                else:
                    record = primitives.gripper_release(robot, allow_live=live)
            except Exception as exc:  # noqa: BLE001 - report the type only
                record = {"action": request["action"], "outcome": "error", "error": type(exc).__name__}
            publish({"kind": "gripper_result", "id": request["id"], "record": record,
                     "finished_ns": time.monotonic_ns()})

    if commands is not None:
        threading.Thread(target=zoom_commands, daemon=True).start()
    if gripper is not None:
        threading.Thread(target=gripper_commands, daemon=True).start()
    if head is not None:
        threading.Thread(target=head_commands, daemon=True).start()
    for eye in EYES:
        threading.Thread(target=read_eye, args=(eye,), daemon=True).start()
        threading.Thread(target=lens_diagnostics, args=(eye,), daemon=True).start()
    threading.Thread(target=head_diagnostics, daemon=True).start()
    stop.wait()


def _lens_result(lens, request):
    """One raw lens operation of the Focus check (#77) as a control message. Never raises."""
    op, eye, value = request["op"], request.get("eye"), request.get("value")
    try:
        if op == "read":
            records = [{"eye": e, "action": "read", **lens.read_eye(e)} for e in EYES]
        else:
            records = [{"set_focus": lambda: lens.set_focus(eye, value), "set_zoom": lambda: lens.set_zoom(eye, value),
                        "homing": lambda: lens.homing(eye), "autofocus": lambda: lens.autofocus(eye)}[op]()]
    except Exception as exc:  # noqa: BLE001 - report the type only
        return {"kind": "lens_result", "id": request["id"], "error": type(exc).__name__,
                "finished_ns": time.monotonic_ns()}
    return {"kind": "lens_result", "id": request["id"], "dry_run": lens.dry_run, "op": op, "records": records,
            "lens": lens.read() if op != "read" and not lens.dry_run else None, "finished_ns": time.monotonic_ns()}


def _inventory_result(robot, settings, request):
    """The Robot inventory's SDK reads (#62), as a control message. Only reads; never raises."""
    from reachy_ai.robot_inventory import sdk_inventory
    try:
        inventory = sdk_inventory(robot)
    except Exception as exc:  # noqa: BLE001 - report the type only
        return {"kind": "inventory_result", "id": request["id"], "error": type(exc).__name__}
    check = inventory.get("neck_sign_check") or {}
    if settings.source == "sim" and check.get("result") == "failed" and "IK call failed" in (check.get("detail") or ""):
        inventory["neck_sign_check"] = {"result": "skipped (sim)",
                                        "detail": "the simulator has no head IK: " + check["detail"]}
    return {"kind": "inventory_result", "id": request["id"], "inventory": inventory}


def _health_result(robot, settings, request, last_health):
    """The pre-capture health check (health.precapture.check) as a control message. Only reads; never raises.

    The pixel-change rule applies on the robot only: the simulator renders a still scene identically."""
    from reachy_ai.health import precapture
    try:
        report = precapture.check(robot, previous=last_health[0], max_clock_offset_s=settings.max_clock_offset_s,
                                  require_pixel_change=settings.source == "robot").to_dict()
    except Exception as exc:  # noqa: BLE001 - report the type only
        return {"kind": "health_result", "id": request["id"], "error": type(exc).__name__}
    last_health[0] = report
    return {"kind": "health_result", "id": request["id"], "report": report}


@dataclass(frozen=True)
class EyeFrame:
    frame_id: str
    sequence: int
    observed_ns: int
    pixels: np.ndarray
    preview: bytes

    def metadata(self):
        height, width = self.pixels.shape[:2]
        return {"frame_id": self.frame_id, "sequence": self.sequence,
                "width": width, "height": height, "encoding": "bgr8",
                "observed_time_ns": self.observed_ns, "capture_time_ns": None}


class StereoService:
    def __init__(self, settings: StereoSettings):
        self.settings = settings
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = None
        self.session = ""
        self.frames: dict[str, EyeFrame] = {}
        self.snapshots: OrderedDict[str, dict] = OrderedDict()
        self.diagnostics: dict[str, Any] = {}
        self.errors: dict[str, str] = {}
        self.rates: dict[str, float] = {}
        self.dropped: dict[str, int] = {}     # lost to a full queue, counted by the SDK process
        self.superseded: dict[str, int] = {}  # delivered, skipped for a newer one of the same source
        self.state = "connecting"
        self.head = None
        self.commands = None
        self._zoom_waits: dict[str, dict] = {}
        self._lens_waits: dict[str, dict] = {}
        self._inventory_waits: dict[str, dict] = {}
        self._health_waits: dict[str, dict] = {}
        self.head_requests = None
        self.head_halt = None
        self._head_waits: dict[str, dict] = {}
        self.head_busy = False
        self.gripper_requests = None
        self.gripper_halt = None
        self._gripper_waits: dict[str, dict] = {}
        self.gripper_busy = False
        self.command_done_ns: int | None = None  # when the last zoom, lens or head command finished
        self.head_target: dict | None = None     # the last live head move's record, until released
        self.last_head_command: dict | None = None  # the last head command that was not refused, any mode

    def start(self):
        self.thread = threading.Thread(target=self._run, name="stereo-acquisition", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)

    def _new_session(self):
        with self.lock:
            self.session = uuid.uuid4().hex
            self.frames.clear()
            self.diagnostics.clear()
            self.errors.clear()
            self.rates.clear()
            self.head = None
            self.dropped = {}
            self.superseded = {}
            self.head_busy = False
            self.gripper_busy = False
            self.head_target = self.last_head_command = None  # a new connection knows nothing of earlier commands

    def _run(self):
        context = mp.get_context("spawn")
        while not self.stop_event.is_set():
            self._new_session()
            messages = context.Queue(maxsize=OBSERVATION_QUEUE)
            control = context.Queue()
            commands = context.Queue(maxsize=ZOOM_QUEUE)
            head_requests, head_halt = context.Queue(maxsize=HEAD_QUEUE), context.Event()
            gripper_requests, gripper_halt = context.Queue(maxsize=GRIPPER_QUEUE), context.Event()
            self.commands, self.head_requests, self.head_halt = commands, head_requests, head_halt
            self.gripper_requests, self.gripper_halt = gripper_requests, gripper_halt
            worker_stop = context.Event()
            worker = context.Process(target=_sdk_worker,
                                     args=(self.settings, messages, control, worker_stop, commands,
                                           (head_requests, head_halt), (gripper_requests, gripper_halt)),
                                     daemon=True)
            worker.start()
            started = time.monotonic()
            try:
                while not self.stop_event.is_set():
                    self._drain(messages, control)
                    with self.lock:
                        ages = [(time.monotonic_ns() - self.frames[e].observed_ns) / 1e9
                                if e in self.frames else time.monotonic() - started for e in EYES]
                    if not worker.is_alive() or max(ages) > self.settings.restart_seconds:
                        LOG.warning("Stereo acquisition reconnecting; source=%s", self.settings.source)
                        break
            finally:
                worker_stop.set()
                worker.join(timeout=0.5)
                if worker.is_alive():
                    worker.terminate()
                    worker.join(timeout=1)
                self._drain_control(control)  # e.g. the error that ended the worker
                messages.close()
                control.close()
                commands.close()
                head_requests.close()
                gripper_requests.close()
                with self.lock:
                    self.state = "reconnecting"
                    self.frames.clear()
            self.stop_event.wait(2)

    def _drain(self, messages, control, timeout=0.2):
        """Apply everything already delivered: the newest frame per eye and the
        newest head readback, then control messages in order. Control goes last
        so an older frame from the same batch cannot clear a newer error."""
        batch = []
        try:
            batch.append(messages.get(timeout=timeout))
            while True:
                batch.append(messages.get_nowait())
        except queue.Empty:
            pass
        newest: dict[str, dict] = {}
        for message in batch:
            source = _source(message)
            if source in newest:
                with self.lock:
                    self.superseded[source] = self.superseded.get(source, 0) + 1
            newest[source] = message
        for message in newest.values():
            self._accept(message)
        self._drain_control(control)

    def _drain_control(self, control):
        while True:
            try:
                self._accept(control.get_nowait())
            except queue.Empty:
                return

    def _accept(self, message):
        kind = message["kind"]
        with self.lock:
            for source, count in message.get("dropped", {}).items():
                # Running totals from the SDK process; messages may apply out of order.
                self.dropped[source] = max(self.dropped.get(source, 0), count)
            if kind == "ready":
                self.diagnostics["sdk_version"] = message["sdk_version"]
                LOG.info("SDK connected; source=%s version=%s", self.settings.source, message["sdk_version"])
            elif kind == "diagnostics":
                self.diagnostics[message["section"]] = message["values"]
                LOG.info("SDK readback %s: %s", message["section"], message["values"])
            elif kind == "zoom_result":
                self._apply_zoom_result(message)
            elif kind == "lens_result":
                self._apply_lens_result(message)
            elif kind in ("inventory_result", "health_result"):
                waits = self._inventory_waits if kind == "inventory_result" else self._health_waits
                wait = waits.get(message["id"])
                if wait is not None:
                    wait["message"] = message
                    wait["event"].set()
            elif kind == "head_result":
                self._apply_head_result(message)
            elif kind == "gripper_result":
                self._apply_gripper_result(message)
            elif kind == "head":
                self.head = {"joints": message["values"], "observed_ns": message["observed_ns"]}
            elif kind == "error":
                self.errors[message.get("eye", "connection")] = message["error"]
                LOG.warning("SDK %s: %s", message.get("eye", "connection"), message["error"])
            elif kind == "frame":
                eye, pixels = message["eye"], message["pixels"]
                if pixels.ndim != 3 or pixels.shape[2] != 3 or pixels.dtype != np.uint8:
                    self.errors[eye] = "UnsupportedFrameFormat"
                    return
                pixels.setflags(write=False)
                height, width = pixels.shape[:2]
                preview = pixels
                if width > self.settings.preview_width:
                    preview = cv2.resize(pixels, (self.settings.preview_width,
                                                max(1, round(height * self.settings.preview_width / width))))
                ok, encoded = cv2.imencode(".jpg", preview, [cv2.IMWRITE_JPEG_QUALITY, 85])
                if not ok:
                    self.errors[eye] = "PreviewEncodeFailed"
                    return
                previous = self.frames.get(eye)
                if previous:
                    elapsed = (message["observed_ns"] - previous.observed_ns) / 1e9
                    self.rates[eye] = 1 / elapsed if elapsed > 0 else 0
                else:
                    LOG.info("%s camera: %sx%s BGR; source timestamps unavailable", eye, width, height)
                self.frames[eye] = EyeFrame(
                    f"{self.session}:{eye}:{message['sequence']}", message["sequence"],
                    message["observed_ns"], pixels, encoded.tobytes(),
                )
                self.errors.pop(eye, None)
                self.state = "live"

    def _apply_zoom_result(self, message):
        """Fold a zoom command's read-back into the diagnostics, so later captures record the real level."""
        self._command_finished(message)
        for record in message.get("records", []):
            if not message.get("dry_run") and record.get("after"):
                self.diagnostics.setdefault(record["eye"], {})["zoom_level"] = record["after"]
        wait = self._zoom_waits.get(message["id"])
        if wait is not None:
            wait["message"] = message
            wait["event"].set()

    def _apply_lens_result(self, message):
        """Fold a live lens command's read-back (zoom_level, zoom, focus) into the diagnostics, so later captures
        record, and the calibration id carries, the real lens state."""
        self._command_finished(message)
        if message.get("op") == "read":
            for record in message.get("records", []):
                values = {k: record.get(k) for k in ("zoom_level", "zoom", "focus") if k in record}
                self.diagnostics.setdefault(record["eye"], {}).update(values)
        elif not message.get("dry_run") and message.get("lens"):
            for eye, values in message["lens"].items():
                self.diagnostics.setdefault(eye, {}).update({k: v for k, v in values.items() if "error" not in k})
        wait = self._lens_waits.get(message["id"])
        if wait is not None:
            wait["message"] = message
            wait["event"].set()

    def request_lens(self, op: str, eye: str | None = None, value: int | None = None,
                     timeout_s: float = 60.0) -> list[dict]:
        """One raw lens operation in the SDK process (#77): 'read', 'set_focus', 'set_zoom', 'homing' or
        'autofocus'. Returns the result records. A read is always sent; the others are live or dry-run by
        `settings.zoom_commands`, and the caller has already checked the confirm. Shares the zoom queue (one at a
        time): CommandBusy while another zoom, lens or inventory request is pending."""
        if op not in ("read", "set_focus", "set_zoom", "homing", "autofocus"):
            raise ValueError(f"unknown lens operation {op!r}")
        if self.commands is None or self.state != "live":
            raise RuntimeError("Camera service is not connected")
        request_id = uuid.uuid4().hex
        wait = {"event": threading.Event(), "message": None}
        with self.lock:
            self._lens_waits[request_id] = wait
        try:
            try:
                self.commands.put_nowait({"id": request_id, "kind": "lens", "op": op, "eye": eye, "value": value})
            except queue.Full:
                raise CommandBusy("A zoom or lens command is already pending") from None
            if not wait["event"].wait(timeout_s):
                raise TimeoutError("No lens result from the camera service")
        finally:
            with self.lock:
                self._lens_waits.pop(request_id, None)
        message = wait["message"]
        if message.get("error"):
            raise RuntimeError(f"Lens command failed ({message['error']})")
        return message["records"]

    def fresh_frames(self, eye: str, count: int, after_ns: int, timeout_s: float = 10.0) -> list[np.ndarray]:
        """`count` distinct frames of `eye` observed after `after_ns` (the child's monotonic clock, as the frame
        stamps are), newest pixels; waits for them. Raises TimeoutError if the camera does not deliver."""
        got: dict[int, np.ndarray] = {}
        deadline = time.monotonic() + timeout_s
        while len(got) < count:
            with self.lock:
                frame = self.frames.get(eye)
                if frame is not None and frame.observed_ns > after_ns:
                    got[frame.sequence] = frame.pixels
            if len(got) >= count:
                break
            if time.monotonic() > deadline:
                raise TimeoutError(f"The {eye} camera delivered {len(got)} of {count} fresh frames")
            time.sleep(0.02)
        return list(got.values())[:count]

    def request_zoom(self, level: str, timeout_s: float = 30.0) -> list[dict]:
        """Ask the SDK process to set both eyes to `level` and wait for the result records.

        Live or dry-run is `settings.zoom_commands`; the caller has already checked the confirm."""
        if self.commands is None or self.state != "live":
            raise RuntimeError("Camera service is not connected")
        request_id = uuid.uuid4().hex
        wait = {"event": threading.Event(), "message": None}
        with self.lock:
            self._zoom_waits[request_id] = wait
        try:
            try:
                self.commands.put_nowait({"id": request_id, "level": level})
            except queue.Full:
                raise CommandBusy("A zoom command is already pending") from None
            if not wait["event"].wait(timeout_s):
                raise TimeoutError("No zoom result from the camera service")
        finally:
            with self.lock:
                self._zoom_waits.pop(request_id, None)
        message = wait["message"]
        if message.get("error"):
            raise RuntimeError(f"Zoom command failed ({message['error']})")
        return message["records"]

    def request_inventory(self, timeout_s: float = INVENTORY_TIMEOUT_S) -> dict:
        """The Robot inventory's SDK reads (#62), from the SDK process that owns the connection. Read-only.

        Needs a connection that has reported ready (the cameras need not be live). Shares the zoom queue, so it
        is refused with CommandBusy while a zoom command is pending."""
        with self.lock:
            ready = self.commands is not None and "sdk_version" in self.diagnostics
        if not ready:
            raise RuntimeError("Robot connection is not ready")
        request_id = uuid.uuid4().hex
        wait = {"event": threading.Event(), "message": None}
        with self.lock:
            self._inventory_waits[request_id] = wait
        try:
            try:
                self.commands.put_nowait({"id": request_id, "kind": "inventory"})
            except queue.Full:
                raise CommandBusy("A zoom command or inventory request is already pending") from None
            if not wait["event"].wait(timeout_s):
                raise TimeoutError("No inventory result from the SDK process")
        finally:
            with self.lock:
                self._inventory_waits.pop(request_id, None)
        message = wait["message"]
        if message.get("error"):
            raise RuntimeError(f"Inventory failed ({message['error']})")
        return message["inventory"]

    def request_health(self, timeout_s: float = HEALTH_TIMEOUT_S) -> dict:
        """The pre-capture health report (health.precapture), from the SDK process that owns the connection.

        Read-only. Raises RuntimeError when the connection has not reported ready (the caller records that as an
        unreachable SDK) and CommandBusy while a zoom, lens or inventory request is pending (they share a queue)."""
        with self.lock:
            ready = self.commands is not None and "sdk_version" in self.diagnostics
        if not ready:
            raise RuntimeError("the robot connection is not ready")
        request_id = uuid.uuid4().hex
        wait = {"event": threading.Event(), "message": None}
        with self.lock:
            self._health_waits[request_id] = wait
        try:
            try:
                self.commands.put_nowait({"id": request_id, "kind": "health"})
            except queue.Full:
                raise CommandBusy("A zoom, lens or inventory request is already pending") from None
            if not wait["event"].wait(timeout_s):
                raise TimeoutError("no health result from the SDK process")
        finally:
            with self.lock:
                self._health_waits.pop(request_id, None)
        message = wait["message"]
        if message.get("error"):
            raise RuntimeError(f"the health check failed to run ({message['error']})")
        return message["report"]

    def _command_finished(self, message):
        finished = message.get("finished_ns")
        if finished is not None:
            self.command_done_ns = max(self.command_done_ns or 0, finished)

    def _apply_head_result(self, message):
        """Remember when the command ended and what the head was last live-commanded to."""
        self._command_finished(message)
        record = message.get("record") or {}
        if record.get("outcome") not in ("refused", "error"):
            self.last_head_command = {k: record.get(k) for k in ("action", "preset", "target_deg", "mode", "outcome")}
        if record.get("mode") == "live":
            if record.get("action") == "release":
                self.head_target = None
            elif record.get("action") in ("move", "stop") and record.get("outcome") != "refused":
                self.head_target = record
        if message["id"] != "stop":
            self.head_busy = False
        wait = self._head_waits.get(message["id"])
        if wait is not None:
            wait["message"] = message
            wait["event"].set()

    def _apply_gripper_result(self, message):
        self._command_finished(message)
        if message["id"] != "stop":
            self.gripper_busy = False
        wait = self._gripper_waits.get(message["id"])
        if wait is not None:
            wait["message"] = message
            wait["event"].set()

    def gripper_motion_mode(self) -> str:
        from reachy_ai import config
        return "live" if self.settings.gripper_motion and config.REACHY_ENABLE_MOTION else "dry-run"

    def request_gripper(self, action: str, target_deg: float | None = None, speed_limit: float | None = None,
                        torque_limit: float | None = None, approved: bool = False, force_zero: float | None = None,
                        timeout_s: float = 60.0) -> dict:
        """Ask the SDK process for a gripper 'read' (no motion), a bounded 'move' or a 'release'; return its record.

        One at a time, and never while the neck moves: CommandBusy otherwise. Live or dry-run is decided in the
        SDK process (primitives + gate); the caller has already checked the confirm."""
        if self.gripper_requests is None or self.state != "live":
            raise RuntimeError("Robot connection is not live")
        request_id = uuid.uuid4().hex
        wait = {"event": threading.Event(), "message": None}
        with self.lock:
            if self.gripper_busy:
                raise CommandBusy("A gripper command is already running; wait for it or press Stop gripper")
            if self.head_busy:
                raise CommandBusy("A head move is running; wait for it before moving the gripper")
            try:
                self.gripper_requests.put_nowait({"id": request_id, "action": action, "target_deg": target_deg,
                                                  "speed_limit": speed_limit, "torque_limit": torque_limit,
                                                  "approved": bool(approved), "force_zero": force_zero})
            except queue.Full:
                raise CommandBusy("A gripper command is already pending") from None
            self.gripper_busy = True
            self._gripper_waits[request_id] = wait
        try:
            if not wait["event"].wait(timeout_s):
                raise TimeoutError("No gripper result from the SDK process")
        finally:
            with self.lock:
                self._gripper_waits.pop(request_id, None)
        return wait["message"]["record"]

    def request_gripper_stop(self, timeout_s: float = 10.0) -> dict:
        """Stop: interrupt a running gripper move and release the gripper. Needs no confirm."""
        if self.gripper_halt is None:
            raise RuntimeError("Robot connection is not live")
        with self.lock:
            wait = self._gripper_waits.setdefault("stop", {"event": threading.Event(), "message": None})
        self.gripper_halt.set()
        try:
            if not wait["event"].wait(timeout_s):
                raise TimeoutError("No stop result from the SDK process")
        finally:
            with self.lock:
                if self._gripper_waits.get("stop") is wait:
                    self._gripper_waits.pop("stop")
        return wait["message"]["record"]

    def neck_sign_check(self) -> dict | None:
        """The SDK process's IK sign check ({result, detail}), or None before it has run."""
        with self.lock:
            return copy.deepcopy(self.diagnostics.get("neck_sign_check"))

    def head_motion_mode(self) -> str:
        from reachy_ai import config
        return "live" if self.settings.head_motion and config.REACHY_ENABLE_MOTION else "dry-run"

    def request_head(self, action: str, preset: str | None = None, approved: bool = False,
                     timeout_s: float = 60.0) -> dict:
        """Ask the SDK process for a head move ('move', with a preset) or a smooth 'release'; return its record.

        One at a time: refused with CommandBusy while another is pending or running. Live or dry-run is
        decided in the SDK process (primitives + gate); the caller has already checked the confirm."""
        if self.head_requests is None or self.state != "live":
            raise RuntimeError("Robot connection is not live")
        request_id = uuid.uuid4().hex
        wait = {"event": threading.Event(), "message": None}
        with self.lock:
            if self.head_busy:
                raise CommandBusy("A head move is already running; wait for it or press Stop")
            if self.gripper_busy:
                raise CommandBusy("A gripper command is running; wait for it before moving the head")
            try:
                self.head_requests.put_nowait({"id": request_id, "action": action, "preset": preset,
                                               "approved": bool(approved)})
            except queue.Full:
                raise CommandBusy("A head command is already pending") from None
            self.head_busy = True
            self._head_waits[request_id] = wait
        try:
            if not wait["event"].wait(timeout_s):
                raise TimeoutError("No head result from the SDK process")
        finally:
            with self.lock:
                self._head_waits.pop(request_id, None)
        return wait["message"]["record"]

    def request_head_stop(self, timeout_s: float = 10.0) -> dict:
        """Stop: interrupt a running move and hold the present neck position. Needs no confirm."""
        if self.head_halt is None:
            raise RuntimeError("Robot connection is not live")
        with self.lock:
            wait = self._head_waits.setdefault("stop", {"event": threading.Event(), "message": None})
        self.head_halt.set()
        try:
            if not wait["event"].wait(timeout_s):
                raise TimeoutError("No stop result from the SDK process")
        finally:
            with self.lock:
                if self._head_waits.get("stop") is wait:
                    self._head_waits.pop("stop")
        return wait["message"]["record"]

    def capture_blocker(self, settle_s: float | None = None, tolerance_deg: float | None = None) -> str | None:
        """Why a procedure capture must wait, or None: frames (and the neck read-back) must be observed
        `settle_s` after the last zoom/head command ended, and the neck must read back within
        `tolerance_deg` of the last live head command."""
        from reachy_ai import config
        settle_s = config.CAPTURE_SETTLE_S if settle_s is None else settle_s
        tolerance_deg = config.NECK_READBACK_TOLERANCE_DEG if tolerance_deg is None else tolerance_deg
        with self.lock:
            if self.head_busy:
                return "A head move is running; capture after it has finished."
            if self.gripper_busy:
                return "A gripper move is running; capture after it has finished."
            ready_ns = None if self.command_done_ns is None else self.command_done_ns + int(settle_s * 1e9)
            if ready_ns is not None and any(f.observed_ns < ready_ns for f in self.frames.values()):
                return f"Frames predate the last command plus {settle_s} s of settling; try again in a moment."
            target = self.head_target
            if target is None:
                return None
            if target.get("action") == "stop":
                return "The head was stopped; move it to a preset before capturing."
            if target.get("outcome") != "reached":
                return f"The last head move did not complete ({target.get('outcome')}); move the head again."
            if self.head is None or (ready_ns is not None and self.head["observed_ns"] < ready_ns):
                return "No neck read-back since the last head move yet; try again in a moment."
            off = []
            for name, goal in target["target_deg"].items():
                present = (self.head["joints"].get(name) or {}).get("present_deg")
                if present is None or abs(present - goal) > tolerance_deg:
                    off.append(f"{name} {present} vs {goal}")
            if off:
                return (f"Neck read-back is more than {tolerance_deg} deg off the command ({'; '.join(off)}); "
                        "capture refused.")
            return None

    def status(self):
        with self.lock:
            eyes = {}
            now = time.monotonic_ns()
            for eye in EYES:
                frame = self.frames.get(eye)
                age = (now - frame.observed_ns) / 1e6 if frame else None
                eyes[eye] = {"state": ("stale" if age > self.settings.stale_seconds * 1000 else "live")
                             if frame else ("disconnected" if eye in self.errors else self.state),
                             "observed_age_ms": round(age, 1) if age is not None else None,
                             "sampled_fps": round(self.rates.get(eye, 0), 1),
                             "queue_drops": self.dropped.get(eye, 0),
                             "superseded": self.superseded.get(eye, 0), "error": self.errors.get(eye),
                             "frame": frame.metadata() if frame else None}
                if frame is None and eyes[eye]["state"] == "live":
                    eyes[eye]["state"] = "connecting"
            skew = None
            if all(e in self.frames for e in EYES):
                skew = abs(self.frames["left"].observed_ns - self.frames["right"].observed_ns) / 1e6
            can_capture = all(eyes[e]["state"] == "live" for e in EYES)
            can_capture = can_capture and skew is not None and skew <= self.settings.max_pair_skew_ms
            return {"schema_version": "1", "source": self.settings.source, "session_id": self.session,
                    "motion_controls": "head and gripper", "head_motion": self.head_motion_mode(),
                    "gripper_motion": self.gripper_motion_mode(), "head_busy": self.head_busy,
                    "gripper_busy": self.gripper_busy, "neck_sign_check": self.neck_sign_check(),
                    "recording": False, "eyes": eyes,
                    "observation_skew_ms": round(skew, 1) if skew is not None else None,
                    "can_capture": can_capture, "diagnostics": dict(self.diagnostics),
                    "delivery": {"observation_queue": OBSERVATION_QUEUE, "policy": "newest kept",
                                 "head_queue_drops": self.dropped.get("head", 0),
                                 "head_superseded": self.superseded.get("head", 0)},
                    "connection_error": self.errors.get("connection"),
                    "timing": "Local SDK frame observation; capture timestamps and exposure sync unavailable",
                    "calibration_id": None, "simulator_backend": None,
                    "preview_fps_limit": self.settings.fps}

    def preview(self, eye):
        with self.lock:
            return self.frames.get(eye)

    def capture(self):
        with self.lock:
            if not self.status()["can_capture"]:
                raise ValueError("Both cameras must be fresh and within the observation-skew limit")
            pair_id = uuid.uuid4().hex
            record = {"pair_id": pair_id, "session_id": self.session, "source": self.settings.source,
                      "pairing": "latest observed frames; not synchronized exposure",
                      "observation_skew_ms": self.status()["observation_skew_ms"],
                      "camera_context": {"calibration_id": None,
                                         "settings_at_connection": copy.deepcopy(
                                             {e: self.diagnostics.get(e) for e in EYES})},
                      "frames": dict(self.frames)}
            # When each eye's frame reached the SDK process, on the wall clock too (observed_ns is monotonic; the
            # two are related here, once per capture). Source capture times are not available (gRPC drops them).
            wall_minus_mono = time.time_ns() - time.monotonic_ns()
            record["frames_received"] = {
                eye: {"observed_time_ns": f.observed_ns, "received_unix_ns": f.observed_ns + wall_minus_mono,
                      "received_utc": _utc_ns(f.observed_ns + wall_minus_mono)}
                for eye, f in record["frames"].items()}
            record["head_command"] = copy.deepcopy(self.last_head_command)
            # Freeze observed readbacks with the pair; never use later live head angles.
            if self.head:
                age_ms = (time.monotonic_ns() - self.head["observed_ns"]) / 1e6
                skew_ms = max(abs(f.observed_ns - self.head["observed_ns"]) / 1e6 for f in self.frames.values())
                record["head_context"] = {**copy.deepcopy(self.head), "age_at_capture_ms": round(age_ms, 1),
                                          "frame_skew_ms": round(skew_ms, 1)}
            self.snapshots[pair_id] = record
            while len(self.snapshots) > 4:
                self.snapshots.popitem(last=False)
            return self.snapshot_metadata(record)

    @staticmethod
    def snapshot_metadata(record):
        return {**{k: v for k, v in record.items() if k not in ("frames", "analysis", "depth", "depth_image")},
                "eyes": {e: {**f.metadata(), "url": f"/api/stereo/pairs/{record['pair_id']}/{e}.jpg"}
                         for e, f in record["frames"].items()}}


def main():
    import uvicorn

    from reachy_ai.stereo_app import create_app

    parser = argparse.ArgumentParser(description="Reachy 1.2 read-only stereo viewer (workstation)")
    parser.add_argument("--source", choices=("sim", "robot"), default="sim")
    parser.add_argument("--robot-host", default=os.environ.get("REACHY_IP"))
    parser.add_argument("--sdk-port", type=int)
    parser.add_argument("--camera-port", type=int)
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--fps", type=float, default=15)
    parser.add_argument("--preview-width", type=int, default=640)
    parser.add_argument("--detector-model", default=os.environ.get("REACHY_DETECTOR_MODEL"),
                        help="Existing tabletop TFLite detector; defaults to tests/best.tflite in this checkout")
    parser.add_argument("--sim-lens", choices=("distorted", "pinhole"), default="distorted",
                        help="Match the simulator's --distortion setting (default: distorted)")
    parser.add_argument("--allow-zoom-commands", action="store_true",
                        help="let a data-capture procedure send zoom and lens (focus, homing, autofocus) commands "
                             "to the cameras after the operator's confirm in the page (default: dry-run, logged "
                             "only)")
    parser.add_argument("--focus-settle", type=float, default=1.0, metavar="SECONDS",
                        help="Focus check: wait this long after a lens command before measuring sharpness "
                             "(default: 1.0)")
    parser.add_argument("--max-clock-offset", type=float, default=PRECAPTURE_MAX_CLOCK_OFFSET_S, metavar="SECONDS",
                        help="pre-capture health check: refuse a capture procedure when the robot's clock is further "
                             "than this from the workstation's (default: REACHY_MAX_CLOCK_OFFSET_S or 2.0)")
    parser.add_argument("--allow-head-motion", action="store_true",
                        help="let a data-capture procedure move the neck (head only) after the operator's confirm "
                             "in the page; also needs REACHY_ENABLE_MOTION=true (default: dry-run, logged only)")
    parser.add_argument("--allow-gripper-motion", action="store_true",
                        help="let the Gripper range procedure move r_gripper (gripper only, never an arm) after the "
                             "operator's confirm in the page; also needs REACHY_ENABLE_MOTION=true "
                             "(default: dry-run, logged only)")
    parser.add_argument("--t3-history-dir", default="outputs/t3_history",
                        help="T3-Analysis history: one JSONL file per session, appended on each confirmed board "
                             "(the viewer's only server-side write; default outputs/t3_history, never committed)")
    parser.add_argument("--scene-memory", default=None,
                        help="scene memory file for the part analysis's 'Add to scene memory' (sim only; written "
                             "only on the operator's confirm; default SCENE_MEMORY_PATH or "
                             "outputs/scene_memory/scene_memory.sqlite)")
    parser.add_argument("--sim-scene", default=os.environ.get("REACHY_SIM_SCENE") or None, metavar="NAME",
                        help="sim: the scene the simulator was launched with (e.g. FWDCenterLabSivaPool); it goes into "
                             "the scene memory's rig identity. Default REACHY_SIM_SCENE")
    parser.add_argument("--sim-panel-url", default=None, metavar="URL",
                        help="sim: the sim camera service (e.g. http://127.0.0.1:8080), read-only (GET /scene) for the "
                             "scene's name, checked against --sim-scene (default: not read)")
    parser.add_argument("--stereo-calibration", default=os.environ.get("REACHY_STEREO_CALIBRATION"),
                        help="Physical source's calibration profile (JSON); "
                             "default calibration/reachy12_stereo_2026_08_27.json")
    args = parser.parse_args()
    if args.source == "robot" and not args.robot_host:
        parser.error("Robot mode requires --robot-host or REACHY_IP")
    settings = StereoSettings(
        source=args.source, robot_host=args.robot_host or "localhost",
        sdk_port=args.sdk_port or (50051 if args.source == "sim" else 50055),
        camera_port=args.camera_port or (50051 if args.source == "sim" else 50057),
        fps=args.fps, preview_width=args.preview_width, zoom_commands=args.allow_zoom_commands,
        head_motion=args.allow_head_motion, gripper_motion=args.allow_gripper_motion,
        focus_settle_s=args.focus_settle, t3_history_dir=args.t3_history_dir,
        max_clock_offset_s=args.max_clock_offset,
        sim_scene=args.sim_scene if args.source == "sim" else None,
        sim_panel_url=args.sim_panel_url if args.source == "sim" else None,
    )
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    uvicorn.run(create_app(settings, detector_model=args.detector_model, sim_lens=args.sim_lens,
                           stereo_calibration=args.stereo_calibration,
                           scene_memory_path=args.scene_memory), host=args.bind, port=args.port,
                access_log=False, timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
