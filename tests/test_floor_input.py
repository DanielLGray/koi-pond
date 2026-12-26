"""The Brio / NoIR helper (tools/floor_input.py) and the pond's side of it (koipond/sensors.py):
three cameras at once - the AI Camera overhead, a Brio on USB, a NoIR on its own Pi."""
import argparse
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
    monkeypatch.setattr(fi, "v4l2_name", lambda node: "Unicam-image")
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


def test_camera_that_only_honours_width_still_uses_calibration_geometry():
    cap = Mock()
    cap.read.return_value = True, np.zeros((360, 640, 3), np.uint8)
    assert fi.read_frame(cap).shape == (480, 640, 3)


@pytest.mark.parametrize("bad", [(-1, 0), (0, -1), (641, 480), (0, 481), (float("inf"), 0), (float("nan"), 0)])
def test_invalid_corner_is_rejected(bad):
    with pytest.raises(ValueError):
        fi.transform_from([bad, (540, 100), (600, 430), (60, 450)], 16 / 9)


def test_camera_settings_fail_early():
    for value in ("16:0", "16:", "nan"):
        with pytest.raises(argparse.ArgumentTypeError):
            fi.aspect_ratio(value)
    for value in ("nan", "-0.1", "1.2"):
        with pytest.raises(argparse.ArgumentTypeError):
            fi.line_height(value)
    for value in (" ", "x" * 25):
        with pytest.raises(argparse.ArgumentTypeError):
            fi.source_name(value)
    assert fi.line_height("0") == 0 and fi.line_height("1") == 1


def test_setup_from_a_phone_without_a_screen(tmp_path):
    path = tmp_path / "brio-map"
    server, key, done = fi.setup_server(FakeCap(), 16 / 9, port=0, map_path=path)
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
    assert np.allclose(np.load(path), done["transform"])   # use the precise --map name, even without .npy
    t.join(5)
    server.server_close()


def test_phone_reports_failed_save_and_allows_retry(tmp_path, monkeypatch):
    path = tmp_path / "map.npy"
    np.save(path, np.eye(3))
    server, key, done = fi.setup_server(FakeCap(), 16 / 9, port=0, map_path=path)
    url = f"http://127.0.0.1:{server.server_address[1]}{key}/corners"
    body = json.dumps([[100, 120], [540, 100], [600, 430], [60, 450]]).encode()
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with monkeypatch.context() as m:
            m.setattr(fi.np, "save", Mock(side_effect=OSError("disk full")))
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(url, body, timeout=5)
            assert exc.value.code == 500 and not done
        assert np.array_equal(np.load(path), np.eye(3)) and list(tmp_path.iterdir()) == [path]
        assert b"Saved" in urllib.request.urlopen(url, body, timeout=5).read()
        assert np.allclose(np.load(path), done["transform"])
    finally:
        server.shutdown()
        server.server_close()
        t.join(5)


def test_simultaneous_steps_have_separate_centres_and_only_new_contacts_fire():
    mask = np.zeros((480, 640), bool)
    mask[470:, 90:111] = True
    first, active = fi.strip_contacts(mask, 479, [])
    assert first == [(100, 479)]
    mask[470:, 390:411] = True
    second, active = fi.strip_contacts(mask, 479, active)
    assert second == [(400, 479)]
    assert fi.strip_contacts(mask, 479, active)[0] == []
    assert fi.strip_contacts(mask, 479, [])[0] == first + second
    mask[470:, :] = True
    assert not fi.strip_contacts(mask, 479, [])[0]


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
    assert len({e["map_id"] for e in events}) == 1
    x, y = touches[0]["points"][0]
    assert 0.25 < x < 0.6 and 0.85 < y < 0.95          # where the foot crossed, as a fraction of the floor



def test_touches_come_back_after_the_room_light_changes_for_good(tmp_path):
    """Evening: the light drops and stays down. Touches used to wait for the old light forever."""
    video = tmp_path / "evening.avi"
    out = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 30, (640, 480))
    rng = np.random.default_rng(2)
    for i in range(330):
        level = 150 if i < 100 else 80                    # (the lights go off at frame 100)
        img = np.full((480, 640, 3), level, np.uint8) + rng.integers(0, 3, (480, 640, 3), dtype=np.uint8)
        if i > 270:
            x = 200 + (i - 270) * 4
            cv2.rectangle(img, (x, 380), (x + 40, 470), (230, 230, 230), -1)     # a foot
        out.write(img)
    out.release()
    np.save(tmp_path / "floor.npy", fi.transform_from([(0, 0), (640, 0), (640, 480), (0, 480)], 16 / 9))
    run = subprocess.run([sys.executable, str(REPO / "tools" / "floor_input.py"), "--camera", str(video),
                          "--map", str(tmp_path / "floor.npy"), "--pipe", "--name", "noir"],
                         capture_output=True, text=True, timeout=60)
    events = [json.loads(line) for line in run.stdout.splitlines()]
    assert "learning the floor again" in run.stderr
    assert any(e["drift"] for e in events)                         # (paused while it relearned...)
    assert not any(e["drift"] for e in events[-20:])               # (...and not for good)
    touches = [e for e in events if e["kind"] == "touch" and e["points"]]
    assert touches, run.stderr[-500:]
    assert len(touches) <= 3                                       # (the light change itself isn't a touch)
    x, y = touches[0]["points"][0]
    assert 0.25 < x < 0.6 and 0.85 < y < 0.95


def _low_view(upside_down=False):
    """A NoIR low at the floor's bottom edge looking up it: the far corners (1, 2) small near the
    horizon, the near ones (3, 4) wide at the bottom of its picture."""
    corners = [(250, 250), (390, 250), (630, 470), (10, 470)]
    if upside_down:
        corners = [(640 - x, 480 - y) for x, y in corners]
    return fi.transform_from(corners, 16 / 9)


@pytest.mark.parametrize("upside_down", [False, True])
def test_each_leg_is_sent_as_a_line_of_sight_towards_the_camera(upside_down):
    t = _low_view(upside_down)
    row = 432 if not upside_down else 48
    toward = fi.toward_camera(t, row)
    assert toward == (-1 if upside_down else 1)
    (p, q), = fi.sights(t, [400 if not upside_down else 240], row, toward)
    assert q[1] > p[1]                       # Q is nearer the camera: further down the floor, towards its edge
    # P, Q and the column's other points are on one line across the floor
    col = 400 if not upside_down else 240
    other = fi.cv2.perspectiveTransform(np.float32([[(col, row - 30 * toward)]]), t)[0][0]
    cross = (q[0] - p[0]) * (other[1] - p[1]) - (q[1] - p[1]) * (other[0] - p[0])
    assert abs(cross) < 1e-4
    assert fi.sights(t, [], row, toward) == []
    # at the picture's edge it still points the camera's way
    (p2, q2), = fi.sights(t, [400 if not upside_down else 240], 479 if not upside_down else 0, toward)
    assert q2[1] > p2[1]


def test_a_full_touch_message_fits_the_relay():
    t = _low_view()
    cols = [60, 160, 260, 360, 460, 560]
    legs = fi.sights(t, cols, 432, 1)
    message = dict(kind="touch", src="a-long-camera-name-24ch", map_id="0123456789abcdef", time=1767000000.123456,
                   points=[[0.123456789, 0.987654321]] * 6, light=123.456789, drift=False, throttled=False,
                   near=[q for _, q in legs], legs=[[p, q] for p, q in legs],
                   view=[[p, q] for p, q in legs[:2]],
                   cam={"row": 0.9, "to": -1, "legs": [[0.1234, 0.9876]] * 6, "touch": [0.1234] * 6})
    assert len(json.dumps(message).encode()) < 2048     # (the relay and the pond drop longer lines)


def test_touches_and_legs_come_with_their_lines_of_sight(tmp_path):
    video = tmp_path / "floor.avi"
    _video(video)
    np.save(tmp_path / "floor.npy", _low_view())
    run = subprocess.run([sys.executable, str(REPO / "tools" / "floor_input.py"), "--camera", str(video),
                          "--map", str(tmp_path / "floor.npy"), "--pipe", "--name", "noir"],
                         capture_output=True, text=True, timeout=60)
    events = [json.loads(line) for line in run.stdout.splitlines()]
    touches = [e for e in events if e["kind"] == "touch" and e["points"]]
    assert touches, run.stderr[-500:]
    first = touches[0]
    assert len(first["near"]) == len(first["points"]) and first["legs"]
    (_, py), (_, qy) = first["points"][0], first["near"][0]
    assert qy > py                                       # (towards the camera, at the floor's bottom edge)
    assert any(e["legs"] for e in events if e["kind"] == "touch" and not e["points"])   # (still there, not new)
    assert all(e["legs"] == [] for e in events[:3] if e["kind"] == "touch")

# ------------------------------------------------------------------ the pond's side
def _reader(monkeypatch, packets, now=100.0):
    from koipond import sensors
    sock = Mock()
    sock.recv.side_effect = [json.dumps(p).encode() for p in packets] + [BlockingIOError()]
    monkeypatch.setattr(sensors.socket, "socket", lambda *a: sock)
    monkeypatch.setattr(sensors.time, "time", lambda: now)
    return sensors.Sensors()


@pytest.mark.parametrize("map_id", ["", "first-map"])
def test_keystone_floor_inputs_follow_preview_cancel_save_and_recalibration(tmp_path, monkeypatch, map_id):
    from koipond.keystone import Keystone
    scene = Mock(w=960, h=540)
    ks = Keystone(tmp_path)
    r = _reader(monkeypatch, [])

    def receive(stamp, brio=map_id):
        packets = [dict(kind=kind, src=src, time=stamp, map_id=token, points=[[1/6, .5]])
                   for kind, src, token in (("hand", "brio", brio), ("foot", "noir", map_id),
                                            ("touch", "noir", map_id))]
        r.sock.recv.side_effect = [json.dumps(p).encode() for p in packets] + [BlockingIOError()]
        r.poll(scene, defer=True)
        return [points[0][0] for points in (scene.hands, scene.feet, r.actions)]

    r.set_keystone(ks)
    assert receive(99.80) == pytest.approx([160]*3)
    inset = [[.1, 0], [.9, 0], [.9, 1], [.1, 1]]
    ks.corners = inset
    r.set_keystone(ks)
    assert receive(99.83) == pytest.approx([80]*3)
    ks.reset()
    r.set_keystone(ks)
    assert receive(99.86) == pytest.approx([160]*3)
    ks.corners = inset
    ks.save()
    r.set_keystone(Keystone(tmp_path))
    assert receive(99.89) == pytest.approx([80]*3)
    assert receive(99.92, "new-map") == pytest.approx([160, 80, 80])
    ks = Keystone(tmp_path)
    ks.reset()
    r.set_keystone(ks)
    assert receive(99.95, "new-map") == pytest.approx([224, 160, 160])
    r.sock.recv.side_effect = [json.dumps(dict(kind="hand", src="brio", time=99.98, map_id="new-map",
                                               points=[[-.05, .5], [-.5, .5]])).encode(), BlockingIOError()]
    r.poll(scene)
    assert np.allclose(scene.hands, [(57.6, 270)])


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


@pytest.mark.parametrize("kind", ["hand", "foot"])
def test_three_players_and_expiry_use_camera_time_per_source(monkeypatch, kind):
    pts = [[x/8, .5] for x in range(1, 7)]
    r = _reader(monkeypatch, [dict(kind=kind, src="a", time=99.8, points=pts),
                              dict(kind=kind, src="a", time=99.79, points=[]),   # out of order
                              dict(kind=kind, src="b", time=99.98, points=[[.5, .25]]),
                              dict(kind=kind, src="c", time=99.7, points=[[.5, .75]])])
    scene = Mock(w=960, h=540)
    r.poll(scene)
    def positions():
        return scene.hands if kind == "hand" else scene.feet
    assert positions() == [(120*i, 270) for i in range(1, 7)] + [(480, 135)]
    r.presented()
    assert "present_ms" not in r.health()[f"{kind}@c"]
    monkeypatch.setattr(time, "time", lambda: 100.1)
    r.sock.recv.side_effect = [BlockingIOError()]
    r.poll(scene)
    assert positions() == [(480, 135)]


def test_empty_pose_before_presentation_does_not_count_as_displayed(monkeypatch):
    r = _reader(monkeypatch, [dict(kind="hand", time=99.9, points=[[.5, .5]]),
                              dict(kind="hand", time=99.95, points=[])])
    scene = Mock(w=960, h=540)
    r.poll(scene)
    r.presented()
    assert not scene.hands and "present_ms" not in r.health()["hand"]


def test_real_floor_touch_marks_the_test_pattern_once(monkeypatch):
    from koipond.config import load
    from koipond.scenes import make_scene
    scene = make_scene("test", (960, 540), load("/nonexistent"))
    touch = dict(kind="touch", time=99.95, points=[[.25, .75]])
    r = _reader(monkeypatch, [touch, touch])
    r.poll(scene)
    assert scene.marks == [[240, 405, "TOUCH", 0.0]]


def test_dark_floor_drains_touches_without_replaying_them_on_wake(monkeypatch):
    scene = Mock(w=960, h=540)
    r = _reader(monkeypatch, [dict(kind="touch", time=99.95, points=[[.25, .75]])])
    assert r.poll(scene, defer=True)
    scene.poke.assert_not_called()
    r.sock.recv.side_effect = [BlockingIOError()]
    assert not r.poll(scene, defer=True)
    r.dispatch(scene)
    r.presented()
    scene.poke.assert_not_called()
    assert "present_ms" not in r.health()["touch"]


def test_diagnostics_read_per_camera_health_without_naming_cameras():
    from koipond import diagnostics
    row = dict(type="metrics", frames=10, fps=30, target_fps=30,
               sensors={"touch@noir": dict(silent_s=.5, drift=True, present_ms=40, timed=True),
                        "hand@brio": dict(silent_s=.2, present_ms=60, timed=True)})
    out = diagnostics.summarize([("metrics", row)])
    assert out["flagged_windows"].get("touch_drift") == 1
    assert "hand_to_present_ms" in out["measurements"] and "touch_to_present_ms" in out["measurements"]
    assert "noir" not in json.dumps(out) and "brio" not in json.dumps(out)


def test_diagnostics_count_each_issue_once_per_window_and_ignore_idle_phone():
    from koipond import diagnostics
    row = dict(type="metrics", sensors={
        "touch@private1": dict(silent_s=.1, drift=True),
        "touch@private2": dict(silent_s=.2, drift=True),
        "touch@private3": dict(silent_s=12, throttled=True),
        "shake@private4": dict(silent_s=35)})
    out = diagnostics.summarize([("metrics", row)])
    assert out["flagged_windows"] == {"touch_drift": 1, "touch_silent": 1}
    assert "private" not in json.dumps(out)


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


def test_where_a_leg_meets_the_floor():
    mask = np.zeros((480, 640), bool)
    mask[300:451, 100:120] = True                 # a leg from above the strip down to its foot at row 450
    mask[200:480, 300:320] = True                 # one too near: it runs off the bottom of the picture
    assert fi.contact_rows(mask, 432, [(100, 120), (300, 320)], 1) == [450, -1]
    flipped = mask[::-1]                           # the same, from a camera mounted upside down
    assert fi.contact_rows(flipped, 47, [(100, 120)], -1) == [29]
    gap = mask.copy()
    gap[440, 100:120] = False                      # (a one-row gap - a shoelace - doesn't end the leg)
    assert fi.contact_rows(gap, 432, [(100, 120)], 1) == [450]


@pytest.mark.parametrize("flag, to", [([], 1), (["--upside-down"], -1)])
def test_without_a_map_it_sends_its_own_picture_positions(tmp_path, flag, to):
    video = tmp_path / "floor.avi"
    _video(video)
    run = subprocess.run([sys.executable, str(REPO / "tools" / "floor_input.py"), "--camera", str(video),
                          "--map", str(tmp_path / "none.npy"), "--pipe", "--name", "noir", *flag],
                         capture_output=True, text=True, timeout=60)
    assert "will learn where the floor is" in run.stderr
    events = [json.loads(line) for line in run.stdout.splitlines()]
    touches = [e for e in events if e["kind"] == "touch"]
    assert touches and all(e["map_id"] == "auto" and e["points"] == [] and "legs" not in e for e in touches)
    assert all(e["cam"]["to"] == to and e["cam"]["row"] == 0.9 for e in touches)
    stepped = [e for e in touches if e["cam"]["touch"]]
    assert stepped, run.stderr[-400:]
    col = stepped[0]["cam"]["touch"][0]
    assert 0.3 < col < 0.6                          # (the foot crossed at x 200-260 of 640)
    assert any(e["cam"]["legs"] for e in touches)
