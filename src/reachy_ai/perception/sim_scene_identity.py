"""Which simulated scene the viewer is looking at, for the RigIdentity of a sim head sweep (#85, #13).

The sim's world must be part of the rig: an entry remembered under FWDCenterLabSivaPool must not be served while the
simulator runs FWDCenterLabSivaPoolBlack. Read-only, and only these sources:

- the scene the operator selected (`--sim-scene NAME`; StereoLauncher.sh passes the scene SivaLabLauncher.sh starts);
- the sim camera service's `GET /scene` (`"scene"`: the scene document's name), when the viewer is given its URL
  (`--sim-panel-url`). It is a GET: nothing in the simulator changes.

When both are there they must agree, or the sweep is refused: the operator's selection and the running simulator
disagree. There is NO read-only scene or compiled-model hash today (the sim's recorder manifest has one but only
writes it into a recording; asked for in reachy-1-2-sim#232), so `scene_sha256` stays None and the scene is known by
its name only. Scene memory then compares the names (scene_memory._why_inactive).

Nothing here moves anything or sends a command.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

#: A scene file's `name`: letters, digits and _ . - (the sim's scenes/*.yaml), never a path.
SCENE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
FROM_CAMERA_SERVICE = "sim camera service GET /scene"
FROM_OPERATOR = "operator (--sim-scene)"
NO_HASH_NOTE = ("the simulator exposes no read-only scene or compiled-model hash (reachy-1-2-sim#232): the scene is "
                "identified by its name only, so a scene file edited in place is not told apart")
TIMEOUT_S = 2.0
MAX_BYTES = 1024 * 1024


class SceneIdentityError(ValueError):
    """The sim scene is not known, or its sources disagree. The message says why."""


@dataclass(frozen=True)
class SimScene:
    name: str
    source: str                       # FROM_CAMERA_SERVICE or FROM_OPERATOR
    sha256: Optional[str] = None      # no read-only source yet (reachy-1-2-sim#232)
    note: str = NO_HASH_NOTE

    def to_dict(self) -> dict:
        return {"name": self.name, "from": self.source, "sha256": self.sha256, "note": self.note}


def scene_name(value, where: str = "--sim-scene") -> str:
    if not isinstance(value, str) or not SCENE_NAME.match(value):
        raise SceneIdentityError(f"{where}: {value!r} is not a scene name (letters, digits and _ . - only)")
    return value


def read_scene_name(base_url: str, timeout_s: float = TIMEOUT_S) -> str:
    """The scene name the sim camera service reports at GET <base_url>/scene. Read-only."""
    url = base_url.rstrip("/") + "/scene"
    if not url.startswith(("http://", "https://")):
        raise SceneIdentityError(f"the sim panel URL must be http(s), got {base_url!r}")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=timeout_s) as answer:  # noqa: S310
            body = answer.read(MAX_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise SceneIdentityError(f"the sim camera service did not answer GET /scene: {exc}") from exc
    if len(body) > MAX_BYTES:
        raise SceneIdentityError("the sim camera service's GET /scene answer is too large")
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise SceneIdentityError("the sim camera service's GET /scene answer is not JSON") from exc
    if not isinstance(payload, dict):
        raise SceneIdentityError("the sim camera service's GET /scene answer is not an object")
    if payload.get("error"):
        raise SceneIdentityError(f"the sim camera service reports no scene: {payload['error']}")
    return scene_name(payload.get("scene"), "the sim camera service's GET /scene")


def resolve(operator_scene: Optional[str], panel_url: Optional[str],
            reader: Callable[[str], str] = read_scene_name) -> SimScene:
    """The sim scene, from the operator's selection and/or the camera service. Refused when neither gives one, or
    when they disagree."""
    selected = None if operator_scene in (None, "") else scene_name(operator_scene)
    read, unread = None, ""
    if panel_url:
        try:
            read = reader(panel_url)
        except SceneIdentityError as exc:
            unread = str(exc)
    if read is not None and selected is not None and read != selected:
        raise SceneIdentityError(f"the simulator's camera service says the scene is {read!r}, but the viewer was "
                                 f"started with --sim-scene {selected!r}. Restart the viewer with the scene the "
                                 "simulator is running.")
    if read is not None:
        return SimScene(read, FROM_CAMERA_SERVICE)
    if selected is not None:
        return SimScene(selected, FROM_OPERATOR, note=NO_HASH_NOTE + ("; " + unread if unread else ""))
    raise SceneIdentityError("The viewer does not know which sim scene it is looking at, so scene memory cannot key "
                             "it: start the viewer with --sim-scene <name> (the scene the simulator was launched "
                             "with), or --sim-panel-url" + (f" ({unread})" if unread else ""))
