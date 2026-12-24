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
    monkeypatch.setattr(calibrate, "notice", lambda *a, **k: None)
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


# ----------------------------------------------------------------- a camera that sends no pictures
class DeadRig:
    """Starts, then never sends a picture (every buffer refused: "Device or resource busy")."""
    size = (640, 480)
    made = []

    def __init__(self, hang_on_close=False, works=False):
        self.closed = False
        self.hang = hang_on_close
        self.works = works
        DeadRig.made.append(self)

    def gray(self, timeout=None):
        if self.works:
            return np.zeros((480, 640), np.uint8)
        time.sleep(min(timeout, 0.05))
        raise TimeoutError("no frame")

    def close(self):
        if self.hang:
            threading.Event().wait(60)
        self.closed = True


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(calibrate, "FIRST_FRAME_S", 0.05)
    monkeypatch.setattr(calibrate, "CLOSE_S", 0.3)
    monkeypatch.setattr("koipond.camera.free_camera", lambda *a, **k: [])
    monkeypatch.setattr("koipond.camera.camera_users", lambda *a, **k: [])
    DeadRig.made = []
    real = calibrate.time.monotonic
    skip = [0.0]

    def sleep(s):                      # the 3 s pause between tries, without the wait
        skip[0] += s
    # (the module's own clock: patching the time module itself would change it for every thread)
    monkeypatch.setattr(calibrate, "time", types.SimpleNamespace(sleep=sleep, monotonic=lambda: real() + skip[0]))


def test_a_camera_that_sends_no_pictures_is_reopened_then_reported(quick):
    display = Display((960, 540), headless=True)
    with pytest.raises(calibrate.CalibrationError, match="sent no pictures"):
        calibrate.start_camera(display, text, lambda: (DeadRig(), True))
    display.close()
    assert len(DeadRig.made) == 3 and all(r.closed for r in DeadRig.made), "three tries, each closed"


def test_a_second_try_that_works_is_used(quick):
    display = Display((960, 540), headless=True)
    opened = calibrate.start_camera(display, text, lambda: (DeadRig(works=len(DeadRig.made) == 1), True))
    display.close()
    assert opened[0] is DeadRig.made[1] and DeadRig.made[0].closed and not DeadRig.made[1].closed


def test_the_report_names_another_program_using_the_camera(quick, monkeypatch):
    monkeypatch.setattr("koipond.camera.camera_users",
                        lambda *a, **k: [{"pid": 812, "comm": "motion", "ppid": 1}])
    display = Display((960, 540), headless=True)
    with pytest.raises(calibrate.CalibrationError, match=r"motion \(process 812\) is using it too"):
        calibrate.start_camera(display, text, lambda: (DeadRig(), True), tries=1)
    display.close()


def test_a_camera_that_wont_close_is_reported_as_stuck(quick):
    display = Display((960, 540), headless=True)
    t0 = time.time()
    with pytest.raises(calibrate.CameraStuck):
        calibrate.start_camera(display, text, lambda: (DeadRig(hang_on_close=True), True))
    display.close()
    assert time.time() - t0 < 5, "it doesn't wait for ever"


def test_setup_says_why_it_stopped_and_lets_the_camera_go(tmp_path, monkeypatch):
    """The reported freeze: the camera stopped during focus, and setup sat on the checkerboard."""
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    from koipond import camera, display as display_mod
    real = display_mod.Display
    monkeypatch.setattr(display_mod, "Display", lambda *a, **k: real(*a, **{**k, "headless": True}))
    monkeypatch.setattr(camera, "free_camera", lambda *a, **k: [])
    rig = StoppedRig(frames=0)
    rig.locked = True                  # (no frames at all once focus starts)
    rig.closed = False
    rig.close = lambda: setattr(rig, "closed", True)
    first = [True]

    def gray(timeout=None):
        if first[0]:                   # the start-up check sees one picture...
            first[0] = False
            return np.zeros((480, 640), np.uint8)
        raise TimeoutError("no frame")  # ...then nothing
    rig.gray = gray
    monkeypatch.setattr(camera, "open_rig", lambda cfg: (rig, True))
    notices = []
    monkeypatch.setattr(calibrate, "notice", lambda d, s, title, detail="", seconds=5: notices.append((title, detail)))
    real_get = pygame.event.get
    pressed = [False]

    def get(*a, **k):                  # someone presses a key at "Press any key to begin"
        out = list(real_get(*a, **k))
        if not pressed[0]:
            pressed[0] = True
            out.append(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_SPACE, scancode=44, unicode=" ", mod=0))
        return out
    monkeypatch.setattr(pygame.event, "get", get)
    with pytest.raises(calibrate.CalibrationError, match="stopped sending pictures"):
        app.setup(types.SimpleNamespace(config="/nonexistent", windowed=True), wait=None,
                  service=True)
    assert rig.closed
    assert notices and notices[0][0] == "Setup didn't finish" and "stopped sending pictures" in notices[0][1]
    assert not setup_mod.due(tmp_path), "not offered again at every restart"


def test_the_service_restarts_itself_when_the_camera_is_stuck(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    from koipond import display as display_mod
    real = display_mod.Display
    monkeypatch.setattr(display_mod, "Display", lambda *a, **k: real(*a, **{**k, "headless": True}))

    def stuck(*a, **k):
        raise calibrate.CameraStuck(calibrate.STUCK)
    monkeypatch.setattr(app, "setup", stuck)

    class Exited(Exception):
        pass

    def hard_exit(code):
        raise Exited(code)
    monkeypatch.setattr(app, "_hard_exit", hard_exit)
    args = types.SimpleNamespace(config="/nonexistent", windowed=True, no_camera=False, demo=False, debug=False,
                                 no_log=False, fps=None, frames=0, screenshot=None, scene="koi")
    with pytest.raises(Exited):
        app.run(args)


def test_the_cli_reports_a_failed_calibration_without_a_traceback(tmp_path, monkeypatch, capfd):
    from koipond import __main__ as cli
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))

    def fails(args):
        raise calibrate.CalibrationError("Only saw 2 of 12 dots.")
    monkeypatch.setattr(app, "calibrate", fails)
    assert cli.main(["calibrate"]) == 1
    out, err = capfd.readouterr()
    assert "Only saw 2 of 12 dots." in out + err and "Traceback" not in out + err


# ----------------------------------------------------------------- Picamera2's waiting captures
class FakeJob:
    def __init__(self):
        import concurrent.futures
        self.f = concurrent.futures.Future()

    def get_result(self, timeout=None):
        return self.f.result(timeout=timeout)

    def cancel(self):
        import concurrent.futures
        self.f.set_exception(concurrent.futures.CancelledError())


class FakePicam:
    """Runs jobs in order, like Picamera2: a capture that never gets a frame holds up stop()."""
    def __init__(self):
        self.lock = threading.Lock()
        self._job_list = []
        self.stopped = False

    def capture_array(self, name="main", wait=None):
        job = FakeJob()
        with self.lock:
            self._job_list.append(job)
        return job

    def cancel_all_and_flush(self):
        with self.lock:
            for job in self._job_list:
                job.cancel()
            self._job_list = []

    def stop(self):
        if self._job_list:              # queued behind the capture: would wait for ever
            threading.Event().wait(60)
        self.stopped = True

    def close(self):
        pass


def test_a_capture_that_timed_out_doesnt_block_closing_the_camera():
    from koipond.camera import CameraRig
    rig = CameraRig.__new__(CameraRig)
    rig.size = (640, 480)
    rig.picam2 = FakePicam()
    with pytest.raises(TimeoutError):
        rig.gray(timeout=0.05)
    done = threading.Event()
    threading.Thread(target=lambda: (rig.close(), done.set()), daemon=True).start()
    assert done.wait(2) and rig.picam2.stopped


def test_an_older_picamera2_without_cancel_all_and_flush():
    from koipond.camera import CameraRig

    class OldPicam(FakePicam):
        cancel_all_and_flush = property(lambda self: (_ for _ in ()).throw(AttributeError()))

    rig = CameraRig.__new__(CameraRig)
    rig.size = (640, 480)
    rig.picam2 = OldPicam()
    assert not hasattr(rig.picam2, "cancel_all_and_flush")
    with pytest.raises(TimeoutError):
        rig.gray(timeout=0.05)
    assert rig.picam2._job_list == []


# ----------------------------------------------------------------- who else has the camera
def _fake_proc(tmp_path, procs):
    """procs: {pid: (comm, ppid, cmdline, [fd targets])}"""
    proc = tmp_path / "proc"
    for pid, (comm, ppid, cmd, targets) in procs.items():
        d = proc / str(pid)
        (d / "fd").mkdir(parents=True)
        (d / "comm").write_text(comm + "\n")
        (d / "stat").write_text(f"{pid} ({comm}) S {ppid} 0 0\n")
        (d / "cmdline").write_bytes(cmd)
        for i, target in enumerate(targets):
            (d / "fd" / str(i)).symlink_to(target)
    return str(proc)


def test_free_camera_ends_only_a_leftover_pond_camera_process(tmp_path):
    from koipond import camera
    proc = _fake_proc(tmp_path, {
        100: ("python3", 1, b"/usr/bin/python3\0-m\0koipond\0preview\0", []),
        101: ("koi-camera", 100, b"python3\0-c\0from multiprocessing.spawn import spawn_main\0", ["/dev/video0"]),
        202: ("koi-camera", 1, b"python3\0-c\0from multiprocessing.spawn import spawn_main\0", ["/dev/video0"]),
        303: ("motion", 1, b"motion\0", ["/dev/video0"]),
        404: ("bash", 1, b"bash\0", ["/dev/null"]),
    })
    killed = []
    assert camera.free_camera({"/dev/video0"}, proc, kill=lambda pid, sig: killed.append(pid)) == [202]
    assert killed == [202], "not a live preview's camera, nor someone else's program"
    users = {u["pid"]: u for u in camera.camera_users({"/dev/video0"}, proc)}
    assert set(users) == {101, 202, 303} and users[303]["comm"] == "motion" and users[101]["ppid"] == 100


def test_camera_nodes_are_the_camera_port_and_isp(tmp_path):
    from koipond import camera
    sysfs = tmp_path / "v4l"
    for n, name in {"video0": "unicam-image", "video1": "unicam-embedded", "video10": "bcm2835-codec-decode",
                    "video13": "bcm2835-isp0-output0", "video20": "Logitech BRIO"}.items():
        (sysfs / n).mkdir(parents=True)
        (sysfs / n / "name").write_text(name + "\n")
    assert camera.camera_nodes(str(sysfs)) == {"/dev/video0", "/dev/video1", "/dev/video13"}


def test_a_camera_process_that_ignores_sigterm_is_ended():
    from koipond.camera import CameraProcess

    class Proc:
        def __init__(self):
            self.alive, self.killed = True, False

        def join(self, timeout=None):
            pass

        def is_alive(self):
            return self.alive

        def terminate(self):
            pass                        # (its handler only asks the camera to close)

        def kill(self):
            self.alive, self.killed = False, True
    cp = CameraProcess.__new__(CameraProcess)
    cp._pump_thread = threading.Thread(target=lambda: None)
    cp.proc = Proc()
    cp.join(0.01)
    assert cp.proc.killed


def test_all_the_tries_share_one_time_limit(quick):
    """Three slow tries mustn't add up past setup's own limit (the watchdog's)."""
    display = Display((960, 540), headless=True)
    with pytest.raises(calibrate.CalibrationError, match="didn't start within"):
        calibrate.start_camera(display, text, lambda: (DeadRig(), True), limit_s=3.0)
    display.close()
    assert len(DeadRig.made) == 1 and DeadRig.made[0].closed
