"""Which sim scene the viewer is looking at (#85, #13): the operator's --sim-scene, checked against the sim camera
service's read-only GET /scene. Offline: the camera service here is a local fake; the live sim is never reached."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from reachy_ai.perception import sim_scene_identity as ident


@pytest.fixture()
def camera_service():
    """A fake sim camera service on localhost. `answer` is what GET /scene returns; `methods` what it was sent."""
    state = {"answer": {"scene": "FWDCenterLabSivaPoolBlack", "cells": [], "objects": []}, "methods": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _answer(self):
            state["methods"].append((self.command, self.path))
            body = json.dumps(state["answer"]).encode()
            self.send_response(200 if self.path == "/scene" else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_PUT = _answer

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()
    server.server_close()


def test_the_camera_service_is_only_read_with_a_get(camera_service):
    assert ident.read_scene_name(camera_service["url"]) == "FWDCenterLabSivaPoolBlack"
    assert camera_service["methods"] == [("GET", "/scene")]


def test_the_operator_and_the_camera_service_agree(camera_service):
    scene = ident.resolve("FWDCenterLabSivaPoolBlack", camera_service["url"])
    assert (scene.name, scene.source, scene.sha256) == ("FWDCenterLabSivaPoolBlack", ident.FROM_CAMERA_SERVICE, None)
    assert "reachy-1-2-sim#232" in scene.to_dict()["note"]


def test_a_disagreement_is_refused(camera_service):
    with pytest.raises(ident.SceneIdentityError, match="FWDCenterLabSivaPoolBlack.*--sim-scene 'FWDCenterLabSivaPool'"):
        ident.resolve("FWDCenterLabSivaPool", camera_service["url"])


def test_the_camera_service_alone_names_the_scene(camera_service):
    assert ident.resolve(None, camera_service["url"]).name == "FWDCenterLabSivaPoolBlack"


def test_with_no_camera_service_the_operators_selection_is_recorded():
    scene = ident.resolve("FWDCenterLabSivaPool", None, reader=pytest.fail)
    assert (scene.name, scene.source) == ("FWDCenterLabSivaPool", ident.FROM_OPERATOR)


def test_an_unreachable_camera_service_falls_back_to_the_operator_and_says_so():
    def down(url):
        raise ident.SceneIdentityError("the sim camera service did not answer GET /scene: refused")

    scene = ident.resolve("FWDCenterLabSivaPool", "http://127.0.0.1:9", reader=down)
    assert scene.source == ident.FROM_OPERATOR and "did not answer" in scene.note
    with pytest.raises(ident.SceneIdentityError, match="--sim-scene <name>.*did not answer"):
        ident.resolve(None, "http://127.0.0.1:9", reader=down)


def test_no_scene_at_all_is_refused():
    with pytest.raises(ident.SceneIdentityError, match="does not know which sim scene"):
        ident.resolve(None, None)


@pytest.mark.parametrize("answer", [{"error": "bad YAML", "cells": []}, {"scene": "../etc/passwd"}, {"scene": 3},
                                    ["not", "an", "object"]])
def test_a_bad_answer_is_an_error_not_a_name(camera_service, answer):
    camera_service["answer"] = answer
    with pytest.raises(ident.SceneIdentityError):
        ident.read_scene_name(camera_service["url"])


@pytest.mark.parametrize("name", ["", "a/b", "../x", "has space", "x" * 200])
def test_a_bad_operator_scene_name_is_refused(name):
    with pytest.raises(ident.SceneIdentityError):
        ident.resolve(name or "/", None)


def test_only_http_urls_are_read():
    with pytest.raises(ident.SceneIdentityError, match="http"):
        ident.read_scene_name("file:///etc/hosts")


def test_the_sim_scene_settings_are_refused_for_the_robot():
    from reachy_ai.stereo import StereoSettings

    with pytest.raises(ValueError, match="simulator only"):
        StereoSettings(source="robot", sim_scene="FWDCenterLabSivaPool")
    assert StereoSettings(source="sim", sim_scene="FWDCenterLabSivaPool").sim_panel_url is None  # not read by default
