"""Pi 4 features: hardware profiles, display output detection, adaptive fps, camera process."""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FAKES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fakes")
os.environ["SDL_VIDEODRIVER"] = "dummy"

import pytest  # noqa: E402

from koipond import config, datalog, hardware  # noqa: E402
from koipond.app import FpsGovernor  # noqa: E402
from koipond.display import connected_outputs  # noqa: E402
from koipond.geometry import Mapper  # noqa: E402
from koipond.tracker import SharedDetections  # noqa: E402


def test_profiles_from_model_strings(monkeypatch):
    monkeypatch.delenv("KOI_PROFILE", raising=False)
    assert hardware.detect("Raspberry Pi 4 Model B Rev 1.5") == "pi4"
    assert hardware.detect("Raspberry Pi 400 Rev 1.0") == "pi4"
    assert hardware.detect("Raspberry Pi Compute Module 4 Rev 1.1") == "pi4"
    assert hardware.detect("Raspberry Pi 3 Model A Plus Rev 1.0") == "pi3"
    assert hardware.detect("Raspberry Pi 5 Model B Rev 1.0") == "pi5"
    assert hardware.detect("") == "desktop"


def test_profile_sets_defaults_but_config_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("KOI_PROFILE", "pi4")
    c = config.load("/nonexistent")
    assert (c["display"]["width"], c["display"]["height"], c["display"]["fps"]) == (1280, 720, 60)
    assert c["display"]["antialias"] and c["camera"]["process"] and c["camera"]["fps"] == 30
    p = tmp_path / "c.toml"
    p.write_text('[display]\nfps = 30\n[camera]\nprocess = false\n')
    c = config.load(str(p))
    assert c["display"]["fps"] == 30 and not c["camera"]["process"] and c["display"]["width"] == 1280
    p.write_text('[display]\nprofile = "pi3"\n')
    c = config.load(str(p))
    assert c["display"]["width"] == 960 and c["display"]["profile"] == "pi3"


def test_example_config_matches_every_profile(monkeypatch):
    example = os.path.join(os.path.dirname(FAKES), "..", "config.example.toml")
    for prof in hardware.PROFILES:
        monkeypatch.setenv("KOI_PROFILE", prof)
        assert config.load(example) == config.load("/nonexistent"), prof


def test_connected_outputs_prefers_the_live_hdmi_card(tmp_path):
    def port(name, status):
        d = tmp_path / name
        d.mkdir()
        (d / "status").write_text(status + "\n")
    port("card0-Writeback-1", "unknown")            # v3d / writeback: not a display
    port("card1-HDMI-A-1", "disconnected")
    port("card1-HDMI-A-2", "connected")             # projector in the second micro-HDMI port
    port("card1-Composite-1", "connected")
    assert connected_outputs(str(tmp_path))[0] == (1, "HDMI-A-2")


def test_fps_governor_steps_down_and_back_up():
    g = FpsGovernor(60)
    for _ in range(300):                 # ~10 s of 33 ms frames: can't hold 60
        change = g.feed(33.0, 25.0)
        if change:
            break
    assert change == (60, 30, "too slow") and g.fps == 30
    t = 0.0
    while t < 70 and not (change := g.feed(33.3, 5.0)):  # lots of headroom: try 60 again
        t += 0.0333
    assert change == (30, 60, "headroom") and g.retry_after == 120.0
    assert FpsGovernor(60, enabled=False).feed(100.0, 90.0) is None
    assert FpsGovernor(24).levels == [24, 20, 15]


@pytest.fixture
def fake_picamera2(monkeypatch):
    monkeypatch.syspath_prepend(FAKES)  # the spawned camera process inherits sys.path
    for m in [m for m in sys.modules if m.startswith("picamera2")]:
        monkeypatch.delitem(sys.modules, m)
    yield


def wait_until(cond, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_camera_process_publishes_and_logs(fake_picamera2, tmp_path):
    from koipond.camera import CameraProcess

    cfg = config.load("/nonexistent")
    dlog = datalog.DataLog(cfg["datalog"], tmp_path)
    shared = SharedDetections()
    cam = CameraProcess(cfg["camera"], Mapper((640, 480), (960, 540)), shared, dlog=dlog, dcfg=cfg["datalog"])
    cam.start()
    try:
        assert wait_until(lambda: shared.snapshot()[1] > 0), "no detections arrived from the camera process"
        cam.snapshot_request.set()
        assert wait_until(lambda: not cam.snapshot_request.is_set())
        pts, _, status, kind = shared.snapshot()
        assert kind == "ai" and status == "ai" and len(pts) == 1 and pts[0][3] == 0
        assert shared.counters["frames"] > 0 and cam.proc.pid != os.getpid()
    finally:
        cam.stop()
        cam.join(5)
    assert not cam.is_alive()
    dlog.close()
    events = [json.loads(line) for line in open(next(tmp_path.glob("events-*.jsonl")))]
    assert any(e["type"] == "camera_status" and e["status"] == "ai" for e in events)
    assert any(e["type"] == "snapshot" for e in events)
    assert list(tmp_path.glob("detections-*.jsonl"))


def test_capture_times_and_timing_pictures_cross_the_process_line(fake_picamera2, tmp_path):
    from koipond.camera import CameraProcess

    cfg = config.load("/nonexistent")
    shared = SharedDetections()
    cam = CameraProcess(cfg["camera"], Mapper((640, 480), (960, 540)), shared, dcfg=cfg["datalog"])
    cam.check.hold_exposure(True)
    cam.check.time_frames(True)
    cam.start()
    frames = []
    try:
        assert wait_until(lambda: shared.snapshot()[1] > 0)
        assert wait_until(lambda: frames.extend(shared.take_lag_frames()) or len(frames) >= 3)
    finally:
        cam.stop()
        cam.join(5)
    assert 0.015 < shared.snapshot()[1] - shared.captured < 1.0, "taken 20 ms before it was sent"
    small, stamp, exposure = frames[0]
    assert small.shape == (120, 160) and exposure == 0.01


def test_camera_process_is_restarted_after_a_crash(fake_picamera2, tmp_path, monkeypatch):
    from koipond.camera import CameraProcess

    monkeypatch.setenv("FAKE_CAMERA_CRASH_AFTER", "40")  # dies hard after ~0.4 s
    cfg = config.load("/nonexistent")
    dlog = datalog.DataLog(cfg["datalog"], tmp_path)
    shared = SharedDetections()
    cam = CameraProcess(cfg["camera"], Mapper((640, 480), (960, 540)), shared, dlog=dlog, dcfg=cfg["datalog"])
    import koipond.camera as cammod
    cam.start()
    try:
        first = cam.proc.pid
        assert wait_until(lambda: cam.restarts >= 1 and cam.is_alive(), timeout=25), "not restarted"
        assert cam.proc.pid != first
        assert shared.counters["errors"] >= 1
    finally:
        cam.stop()
        cam.join(5)
        dlog.close()
    events = [json.loads(line) for line in open(next(tmp_path.glob("events-*.jsonl")))]
    assert any(e["type"] == "camera_process_exit" and e["code"] == 9 for e in events)
    assert cammod  # imported for clarity


def test_a_hung_camera_process_is_restarted(fake_picamera2, tmp_path, monkeypatch):
    """libcamera can hang rather than crash: the process is alive but silent."""
    from koipond.camera import CameraProcess

    monkeypatch.setenv("FAKE_CAMERA_HANG_AFTER", "30")   # freezes after ~0.3 s of frames
    monkeypatch.setattr(CameraProcess, "STALL", 1.5)
    cfg = config.load("/nonexistent")
    cfg["camera"]["detector"] = "motion"
    dlog = datalog.DataLog(cfg["datalog"], tmp_path)
    shared = SharedDetections()
    cam = CameraProcess(cfg["camera"], Mapper((640, 480), (960, 540)), shared, dlog=dlog, dcfg=cfg["datalog"])
    cam.start()
    try:
        first = cam.proc.pid
        assert wait_until(lambda: cam.restarts >= 1 and cam.is_alive(), timeout=30), "not restarted"
        assert cam.proc.pid != first
    finally:
        cam.stop()
        cam.join(5)
        dlog.close()
    events = [json.loads(line) for line in open(next(tmp_path.glob("events-*.jsonl")))]
    assert any(e["type"] == "camera_stall" and e["had_frames"] for e in events)


def test_probe_is_ram_only_and_separate_from_study(fake_picamera2, tmp_path):
    from koipond.camera import CameraProcess
    cfg = config.load("/nonexistent")
    dlog = datalog.DataLog(cfg["datalog"], tmp_path)
    shared = SharedDetections()
    cam = CameraProcess(cfg["camera"], Mapper((640, 480), (960, 540)), shared, dlog=dlog, dcfg=cfg["datalog"])
    cam.start()
    try:
        assert wait_until(lambda: shared.snapshot()[1] > 0)
        rid = cam.check.request()
        frames = []

        def arrived():
            frame = shared.take_check_frame(rid)
            if frame is not None:
                frames.append(frame)
            return bool(frames)

        assert wait_until(arrived)
        assert frames[0].shape == (480, 640)
        assert shared.confidence == .8
    finally:
        cam.stop()
        cam.join(5)
        dlog.close()
    assert not list((tmp_path / "snapshots").iterdir())


def test_a_stall_says_whether_frames_kept_coming(fake_picamera2, tmp_path, monkeypatch):
    """An AI Camera whose network stops but whose sensor doesn't: the stall says so."""
    from koipond.camera import CameraProcess

    monkeypatch.setenv("FAKE_IMX500_SILENT_AFTER", "20")
    monkeypatch.setattr(CameraProcess, "STALL", 4.5)     # (frames without results are reported every 2 s)
    cfg = config.load("/nonexistent")
    dlog = datalog.DataLog(cfg["datalog"], tmp_path)
    shared = SharedDetections()
    cam = CameraProcess(cfg["camera"], Mapper((640, 480), (960, 540)), shared, dlog=dlog, dcfg=cfg["datalog"])
    cam.start()
    try:
        assert wait_until(lambda: shared.counters["inferences"] >= 20, timeout=30)
        assert wait_until(lambda: shared.counters["frames"] >= 40, timeout=10), "frames not counted"
        assert shared.counters["inferences"] == 20          # (the metrics: fps > 0, inference_hz 0)
        assert wait_until(lambda: cam.restarts >= 1, timeout=30), "not restarted"
    finally:
        cam.stop()
        cam.join(5)
        dlog.close()
    events = [json.loads(line) for line in open(next(tmp_path.glob("events-*.jsonl")))]
    stalls = [e for e in events if e["type"] == "camera_stall"]
    assert stalls and stalls[0]["frames_without_results"] > 10
