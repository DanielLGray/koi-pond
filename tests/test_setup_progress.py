"""Setup and calibration show that they're working: the camera start (minutes, the first time on the
AI Camera) used to leave the floor blank, which looked stuck."""
import threading
import time
import types

import numpy as np
import pygame
import pytest

from koipond import app, calibrate
from koipond import setup as setup_mod
from koipond.display import Display
from koipond.ui import text


def _frames(display):
    shown = []
    real = display.present

    def present():
        shown.append(hash(pygame.image.tobytes(display.canvas, "RGB")))
        real()
    display.present = present
    return shown


class SlowRig:
    size = (640, 480)

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def test_the_projector_shows_the_camera_starting_until_it_is_ready():
    display = Display((960, 540), headless=True)
    shown = _frames(display)
    rig = SlowRig()

    def opener():
        time.sleep(0.5)          # the IMX500 loading its model
        return rig, True
    assert calibrate.start_camera(display, text, opener) == (rig, True)
    display.close()
    assert len(shown) >= 5, "kept drawing while the camera started"
    assert len(set(shown)) >= 3, "and the picture moved (the dots go round)"


def test_a_camera_that_never_starts_gives_up_and_is_let_go(monkeypatch):
    display = Display((960, 540), headless=True)
    rig = SlowRig()
    go = threading.Event()

    def opener():
        go.wait(5)
        return rig, True
    with pytest.raises(calibrate.CalibrationError, match="didn't start"):
        calibrate.start_camera(display, text, opener, limit_s=0.3)
    go.set()
    for _ in range(50):
        if rig.closed:
            break
        time.sleep(0.02)
    display.close()
    assert rig.closed, "the late camera is closed, not left holding the device"


def test_stopping_the_service_while_the_camera_starts(monkeypatch):
    display = Display((960, 540), headless=True)
    with pytest.raises(calibrate.CalibrationError, match="stopped"):
        calibrate.start_camera(display, text, lambda: time.sleep(1) or (SlowRig(), True), stop=lambda: True)
    display.close()


def test_an_error_opening_the_camera_comes_through():
    display = Display((960, 540), headless=True)

    def opener():
        raise ImportError("No module named 'picamera2'")
    with pytest.raises(ImportError):
        calibrate.start_camera(display, text, opener)
    display.close()


def test_camera_is_released_if_the_progress_display_fails(monkeypatch):
    display = Display((960, 540), headless=True)
    ready = threading.Event()
    closed = threading.Event()
    rig = types.SimpleNamespace(close=closed.set)

    def opener():
        ready.wait(2)
        return rig, True

    def broken():
        raise RuntimeError("projector disconnected")

    monkeypatch.setattr(display, "present", broken)
    try:
        with pytest.raises(RuntimeError, match="disconnected"):
            calibrate.start_camera(display, text, opener)
    finally:
        ready.set()
        display.close()
    assert closed.wait(1)


@pytest.mark.parametrize("error", [OSError("device unavailable"), ImportError("missing picamera2")])
def test_real_open_errors_do_not_repeat_setup_every_boot(tmp_path, monkeypatch, error):
    from koipond import camera
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")

    def missing(cfg):
        raise error

    monkeypatch.setattr(camera, "open_rig", missing)
    with pytest.raises(type(error)):
        app.setup(types.SimpleNamespace(config="/nonexistent", windowed=True), wait=.1, service=True)
    assert not setup_mod.due(tmp_path)
    setup_mod.request(tmp_path)
    assert setup_mod.due(tmp_path)


def test_setup_opens_the_projector_before_the_camera(tmp_path, monkeypatch):
    """...and a camera that won't start doesn't hold up every restart: setup waits to be asked."""
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    order = []
    from koipond import camera, display as display_mod
    real = display_mod.Display

    def made(*a, **k):
        order.append("display")
        return real(*a, **{**k, "headless": True})
    monkeypatch.setattr(display_mod, "Display", made)

    def no_camera(cfg):
        order.append("camera")
        raise calibrate.CalibrationError("The camera didn't start within 5 minutes.")
    monkeypatch.setattr(camera, "open_rig", no_camera)
    assert setup_mod.due(tmp_path)
    with pytest.raises(calibrate.CalibrationError):
        app.setup(types.SimpleNamespace(config="/nonexistent", windowed=True), wait=1, service=True)
    assert order == ["display", "camera"]
    assert not setup_mod.due(tmp_path), "not offered again at every restart"


class StoppedRig:
    """A camera that stops a few frames after the exposure is locked."""
    size = (640, 480)

    def __init__(self, frames=3):
        self.left = frames
        self.locked = self.unlocked = False

    def gray(self, timeout=None):
        assert timeout, "calibration always asks with a timeout"
        time.sleep(0.02)
        if self.locked:
            if self.left <= 0:
                raise TimeoutError("no frame")
            self.left -= 1
        return np.zeros((480, 640), np.uint8)

    def rgb_sample(self, timeout=None):
        return np.zeros((240, 320, 3))

    def lock_exposure(self, timeout=None):
        self.locked = True

    def unlock_exposure(self):
        self.unlocked = True


def test_calibration_says_so_when_the_camera_stops(tmp_path):
    display = Display((960, 540), headless=True)
    rig = StoppedRig()
    with pytest.raises(calibrate.CalibrationError, match="stopped sending pictures"):
        calibrate.run(display, rig, tmp_path / "calibration.json", text=text)
    display.close()
    assert rig.unlocked
    assert not (tmp_path / "calibration.json").exists()


def test_calibration_shows_which_dot_it_is_on(tmp_path, monkeypatch):
    from tests.test_core import FakeRig
    import math
    monkeypatch.setattr(calibrate.time, "sleep", lambda s: None)
    monkeypatch.setattr(calibrate, "_wait", lambda d, r, s: None)
    seen = []
    real_busy = calibrate.busy

    def busy(display, say, title, detail="", **k):
        seen.append((detail, k.get("progress")))
        real_busy(display, say, title, detail, **k)
    monkeypatch.setattr(calibrate, "busy", busy)
    display = Display((960, 540), headless=True)
    a = math.radians(4)
    H = np.array([[1.7 * math.cos(a), -1.7 * math.sin(a), -60], [1.7 * math.sin(a), 1.7 * math.cos(a), -110], [0, 0, 1]])
    rms, n = calibrate.run(display, FakeRig(display, H), tmp_path / "calibration.json", text=text)
    display.close()
    assert n >= 10 and rms < 3.0, "the progress screens don't get in the way of the dots"
    assert [d for d, _ in seen][:2] == ["Dot 1 of 12 - keep the floor clear", "Dot 2 of 12 - keep the floor clear"]
    assert len(seen) == 12 and seen[-1][1] == pytest.approx(11 / 12)


def test_the_camera_rig_turns_a_missing_frame_into_a_timeout():
    import concurrent.futures
    from koipond.camera import CameraRig

    class Job:
        def __init__(self, value=None):
            self.f = concurrent.futures.Future()
            if value is not None:
                self.f.set_result(value)

        def get_result(self, timeout=None):
            return self.f.result(timeout=timeout)

    class Cam:
        def __init__(self, value=None):
            self.value = value

        def capture_array(self, name="main", wait=None):
            assert wait is False
            return Job(self.value)

    rig = CameraRig.__new__(CameraRig)
    rig.size = (4, 2)
    rig.picam2 = Cam(np.arange(24, dtype=np.uint8).reshape(4, 6))
    assert rig.gray(timeout=1).shape == (2, 4)
    rig.picam2 = Cam()
    with pytest.raises(TimeoutError):
        rig.gray(timeout=0.05)
