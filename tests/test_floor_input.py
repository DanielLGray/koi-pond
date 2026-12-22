"""The Brio / NoIR helper (tools/floor_input.py) and the pond's side of it (koipond/sensors.py):
three cameras at once - the AI Camera overhead, a Brio on USB, a NoIR on its own Pi."""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import types
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO))
import floor_input as fi  # noqa: E402


def test_it_never_takes_the_pis_own_camera_port(monkeypatch):
    """On the pond Pi /dev/video0 is the AI Camera's port: the old default (--camera 0) opened it."""
    monkeypatch.setattr(fi.os.path, "exists", lambda p: True)
    monkeypatch.setattr(fi, "v4l2_name", lambda node: "unicam-image")
    with pytest.raises(SystemExit, match="camera port"):
        fi.open_capture("0")


def test_brio_is_found_by_name(monkeypatch):
    monkeypatch.setattr(fi.glob, "glob", lambda pattern: [
        "/dev/v4l/by-id/usb-Generic_HD_Webcam-video-index0",
        "/dev/v4l/by-id/usb-046d_Logitech_BRIO_1A2B3C-video-index0"])
    assert fi.find_usb_camera("brio").endswith("Logitech_BRIO_1A2B3C-video-index0")
    assert "BRIO" in fi.find_usb_camera("usb")                  # any USB camera: the Brio first
    monkeypatch.setattr(fi.glob, "glob", lambda pattern: ["/dev/v4l/by-id/usb-Generic_HD_Webcam-video-index0"])
    assert "Generic" in fi.find_usb_camera("usb")
    monkeypatch.setattr(fi.glob, "glob", lambda pattern: [])
    with pytest.raises(SystemExit, match="No Brio"):
        fi.find_usb_camera("brio")


def test_tapped_corners_map_onto_the_numbered_brackets():
    taps = [(100, 120), (540, 100), (600, 430), (60, 450)]      # a side view: a trapezoid
    m = fi.transform_from(taps, 16 / 9)
    got = cv2.perspectiveTransform(np.float32([taps]), m)[0]
    ix, iy = 16 / 540 / (16 / 9), 16 / 540
    assert np.allclose(got, [[ix, iy], [1 - ix, iy], [1 - ix, 1 - iy], [ix, 1 - iy]], atol=1e-4)
    with pytest.raises(ValueError):
        fi.transform_from([(100, 120), (600, 430), (540, 100), (60, 450)], 16 / 9)   # out of order


class FakeCap:
    def read(self):
        return True, np.full((480, 640, 3), 90, np.uint8)


def test_setup_from_a_phone_without_a_screen():
    server, key, done = fi.setup_server(FakeCap(), 16 / 9, port=0)
    port = server.server_address[1]
    t = threading.Thread(target=lambda: [server.handle_request() for _ in range(4)], daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}{key}"
    page = urllib.request.urlopen(base, timeout=5).read().decode()
    assert f"{key}/frame.jpg" in page and f"{key}/corners" in page
    jpg = urllib.request.urlopen(base + "/frame.jpg", timeout=5).read()
    assert jpg[:2] == b"\xff\xd8"
    with pytest.raises(urllib.error.HTTPError):       # no secret, no page
        urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5)
    body = json.dumps([[100, 120], [540, 100], [600, 430], [60, 450]]).encode()
    reply = urllib.request.urlopen(urllib.request.Request(base + "/corners", data=body), timeout=5).read()
    assert b"Saved" in reply and done["transform"].shape == (3, 3)
    t.join(5)
    server.server_close()


def _video(path, frames=150):
    """A recorded floor: still for a while, then something steps across the touch strip."""
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 30, (640, 480))
    rng = np.random.default_rng(1)
    for i in range(frames):
        img = np.full((480, 640, 3), 70, np.uint8) + rng.integers(0, 3, (480, 640, 3), dtype=np.uint8)
        if i > 90:
            x = 200 + (i - 90) * 4
            cv2.rectangle(img, (x, 380), (x + 40, 470), (230, 230, 230), -1)     # a foot
        out.write(img)
    out.release()


def test_a_step_across_the_strip_becomes_a_touch_with_its_source(tmp_path):
    video = tmp_path / "floor.avi"
    _video(video)
    np.save(tmp_path / "floor.npy", fi.transform_from([(0, 0), (640, 0), (640, 480), (0, 480)], 16 / 9))
    run = subprocess.run([sys.executable, str(REPO / "tools" / "floor_input.py"), "--camera", str(video),
                          "--map", str(tmp_path / "floor.npy"), "--pipe", "--name", "brio"],
                         capture_output=True, text=True, timeout=60)
    events = [json.loads(line) for line in run.stdout.splitlines()]
    touches = [e for e in events if e["kind"] == "touch" and e["points"]]
    assert touches, run.stderr[-500:]
    assert all(e["src"] == "brio" for e in events)
    x, y = touches[0]["points"][0]
    assert 0.25 < x < 0.6 and 0.85 < y < 0.95          # where the foot crossed, as a fraction of the floor


# ------------------------------------------------------------------ the pond's side
def _reader(monkeypatch, packets, now=100.0):
    from koipond import sensors
    sock = Mock()
    sock.recv.side_effect = [json.dumps(p).encode() for p in packets] + [BlockingIOError()]
    monkeypatch.setattr(sensors.socket, "socket", lambda *a: sock)
    monkeypatch.setattr(sensors.time, "time", lambda: now)
    return sensors.Sensors()


def test_two_cameras_hands_add_up_instead_of_taking_turns(monkeypatch):
    t = 99.95
    r = _reader(monkeypatch, [dict(kind="hand", src="brio", time=t, points=[[.25, .5]]),
                              dict(kind="hand", src="noir", time=t, points=[[.75, .5]]),
                              dict(kind="touch", src="noir", time=t, points=[]),
                              dict(kind="noir", src="noir", time=t, points=[])])
    scene = Mock(w=960, h=540)
    r.poll(scene)
    assert sorted(scene.hands) == [(240, 270), (720, 270)]
    health = r.health()
    assert {"hand@brio", "hand@noir", "touch@noir", "noir@noir"} <= set(health)


def test_one_camera_going_quiet_shows_in_its_own_health(monkeypatch):
    r = _reader(monkeypatch, [dict(kind="touch", src="brio", time=99.95, points=[])])
    scene = Mock(w=960, h=540)
    r.poll(scene)
    r.metrics["touch@noir"] = dict(age_ms=10, light=50, drift=False, throttled=False)
    r.last["touch@noir"] = 80.0                         # the NoIR's last word was 20 s ago
    h = r.health()
    assert h["touch@noir"]["silent_s"] == 20.0 and h["touch@brio"]["silent_s"] < 1


def test_diagnostics_read_per_camera_health_without_naming_cameras():
    from koipond import diagnostics
    row = dict(type="metrics", frames=10, fps=30, target_fps=30,
               sensors={"touch@noir": dict(silent_s=.5, drift=True, present_ms=40, timed=True),
                        "hand@brio": dict(silent_s=.2, present_ms=60, timed=True)})
    out = diagnostics.summarize([("metrics", row)])
    assert out["flagged_windows"].get("touch_drift") == 1
    assert "hand_to_present_ms" in out["measurements"] and "touch_to_present_ms" in out["measurements"]
    assert "noir" not in json.dumps(out) and "brio" not in json.dumps(out)


def test_the_relay_passes_lines_from_another_pi(tmp_path):
    """`floor_input.py --pipe | ssh pond 'python3 -m koipond.sensors'`: lines in, UDP out."""
    listen = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        listen.bind(("127.0.0.1", 8766))
    except OSError:
        pytest.skip("port 8766 is busy")
    listen.settimeout(5)
    try:
        line = json.dumps(dict(kind="noir", src="noir", time=time.time(), points=[])) + "\n"
        subprocess.run([sys.executable, "-m", "koipond.sensors"], input=line.encode(), cwd=REPO, timeout=20,
                       check=True, env=dict(os.environ, PYTHONPATH=str(REPO)))
        got = json.loads(listen.recv(2048))
        assert got["kind"] == "noir" and got["src"] == "noir"
    finally:
        listen.close()


def test_noir_mode_reads_the_pi_camera(monkeypatch):
    """--noir goes through Picamera2 (on the NoIR's own Pi)."""
    frames = []

    class Cam:
        def __init__(self, n):
            frames.append(("opened", n))

        def create_preview_configuration(self, main):
            assert main == {"size": (640, 480), "format": "RGB888"}
            return main

        def configure(self, c):
            pass

        def start(self):
            pass

        def capture_array(self):
            return np.zeros((480, 640, 3), np.uint8)

    monkeypatch.setitem(sys.modules, "picamera2", types.SimpleNamespace(Picamera2=Cam))
    cap = fi.open_noir(0)
    ok, frame = cap.read()
    assert ok and frame.shape == (480, 640, 3) and frames == [("opened", 0)]
