"""Exercise the camera thread against a fake picamera2 / IMX500 (no hardware needed)."""
import os
import sys
import time
import types

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class FakeIntrinsics:
    task = "object detection"
    postprocess = None
    bbox_normalization = False
    bbox_order = "yx"
    labels = None
    ignore_dash_labels = None

    def update_with_defaults(self):
        pass


class FakeIMX500:
    camera_num = 0

    def __init__(self, model):
        self.network_intrinsics = FakeIntrinsics()

    def get_outputs(self, md, add_batch=False):
        # one person (class 0) in the middle, one low-score cat, one chair (class 61)
        boxes = np.array([[0.4, 0.45, 0.6, 0.55], [0.1, 0.1, 0.2, 0.2], [0.7, 0.7, 0.9, 0.9]], np.float32)
        scores = np.array([0.8, 0.2, 0.9], np.float32)
        classes = np.array([0, 16, 61], np.float32)
        return [boxes[None], scores[None], classes[None]]

    def get_input_size(self):
        return (320, 320)

    def convert_inference_coords(self, coords, md, picam2):
        y0, x0, y1, x1 = coords
        return (int(x0 * 640), int(y0 * 480), int((x1 - x0) * 640), int((y1 - y0) * 480))


class FakePicamera2:
    def __init__(self, num=0):
        pass

    def create_preview_configuration(self, **kw):
        assert kw["main"]["format"] == "YUV420"
        return kw

    def configure(self, cfg):
        self.cfg = cfg

    def start(self):
        pass

    def camera_configuration(self):
        return {"main": {"size": (640, 480)}}

    def capture_metadata(self):
        time.sleep(0.01)
        return {}

    def capture_array(self, stream):
        time.sleep(0.01)
        return np.zeros((720, 640), np.uint8)

    def capture_request(self):
        time.sleep(0.01)
        return FakeRequest()

    def set_controls(self, c):
        pass

    def stop(self):
        pass

    def close(self):
        pass


class FakeRequest:
    def get_metadata(self):
        return {}

    def make_array(self, stream):
        return np.full((720, 640), 90, np.uint8)

    def release(self):
        pass


def install_fakes(monkeypatch):
    pc2 = types.ModuleType("picamera2")
    pc2.Picamera2 = FakePicamera2
    dev = types.ModuleType("picamera2.devices")
    dev.IMX500 = FakeIMX500
    imx = types.ModuleType("picamera2.devices.imx500")
    imx.NetworkIntrinsics = FakeIntrinsics
    for name, mod in (("picamera2", pc2), ("picamera2.devices", dev), ("picamera2.devices.imx500", imx)):
        monkeypatch.setitem(sys.modules, name, mod)


def test_ai_worker_publishes_people(monkeypatch):
    install_fakes(monkeypatch)
    from koipond import config
    from koipond.camera import CameraWorker
    from koipond.geometry import Mapper
    from koipond.tracker import SharedDetections

    cfg = config.load("/nonexistent")
    shared = SharedDetections()
    w = CameraWorker(cfg["camera"], Mapper((640, 480), (960, 540)), shared)
    w.start()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and shared.snapshot()[1] == 0:
        time.sleep(0.02)
    w.stop()
    w.join(2)
    pts, stamp, status, kind = shared.snapshot()
    assert kind == "ai" and status == "ai"
    assert len(pts) == 1, pts  # the cat is below threshold, the chair isn't a wanted class
    x, y, r, cls, size, tall = pts[0]
    assert cls == 0
    assert abs(x - 480) < 2 and abs(y - 270) < 2 and 25 <= r <= 160
    # 64x96 camera px box, scaled ~1.31 onto a 540-high pond: looks ~0.19 of the picture tall
    assert 0.16 < size < 0.22, size


def test_motion_worker_runs(monkeypatch):
    install_fakes(monkeypatch)
    from koipond import config
    from koipond.camera import CameraWorker
    from koipond.geometry import Mapper
    from koipond.tracker import SharedDetections

    cfg = config.load("/nonexistent")
    cfg["camera"]["detector"] = "motion"
    shared = SharedDetections()
    w = CameraWorker(cfg["camera"], Mapper((640, 480), (960, 540)), shared)
    w.start()
    time.sleep(0.3)
    w.stop()
    w.join(2)
    assert shared.snapshot()[3] == "motion"


def test_ai_worker_logs_detections_and_snapshot(monkeypatch, tmp_path):
    install_fakes(monkeypatch)
    import json

    from koipond import config, datalog
    from koipond.camera import CameraWorker
    from koipond.geometry import Mapper
    from koipond.tracker import SharedDetections

    cfg = config.load("/nonexistent")
    dlog = datalog.DataLog(cfg["datalog"], tmp_path)
    shared = SharedDetections()
    w = CameraWorker(cfg["camera"], Mapper((640, 480), (960, 540)), shared, dlog=dlog, dcfg=cfg["datalog"])
    w.snapshot_request.set()
    w.start()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and (w.snapshot_request.is_set() or shared.counters["points"] == 0):
        time.sleep(0.02)
    w.stop()
    w.join(2)
    dlog.close()
    assert shared.counters["frames"] > 0 and shared.counters["points"] > 0
    det = [json.loads(line) for line in open(next(tmp_path.glob("detections-*.jsonl")))]
    first = {d["c"]: d for d in det[0]["det"]}
    assert first[0]["use"] is True            # person above threshold
    assert first[16]["use"] is False          # weak cat, logged for tuning (0.2 >= floor 0.15)
    assert first[61]["use"] is False          # unwanted class still logged
    events = [json.loads(line) for line in open(next(tmp_path.glob("events-*.jsonl")))]
    snaps = [e for e in events if e["type"] == "snapshot"]
    assert snaps and snaps[0]["kind"] == "camera" and (tmp_path / "snapshots" / snaps[0]["file"]).exists()
    assert any(e["type"] == "camera_status" and e["status"] == "ai" for e in events)


def test_reviewed_model_uses_room_ids_in_live_and_camera_test():
    from koipond import camera
    imx = FakeIMX500("test")
    imx.network_intrinsics.labels = camera.ROOM_LABELS
    rig = types.SimpleNamespace(imx500=imx, intrinsics=imx.network_intrinsics, picam2=None)
    raw = camera.ai_points(rig, {}, .4)
    assert raw[0][3] == camera.KID
    assert camera.wanted_classes(rig, {"classes": ["person"]}, True) == {
        camera.KID, camera.ADULT, camera.HAND, camera.FOOT, camera.TOY}


class StampedCamera(FakePicamera2):
    """Frames with the camera's own timestamps (the kernel's monotonic clock), taken 30 ms ago."""

    def capture_metadata(self):
        time.sleep(0.01)
        return {"SensorTimestamp": time.monotonic_ns() - 30_000_000, "ExposureTime": 8000}

    def capture_request(self):
        time.sleep(0.01)
        req = FakeRequest()
        stamp = time.monotonic_ns() - 30_000_000
        req.get_metadata = lambda: {"SensorTimestamp": stamp, "ExposureTime": 8000}
        return req


def test_capture_times_and_timing_pictures(monkeypatch):
    install_fakes(monkeypatch)
    monkeypatch.setattr(sys.modules["picamera2"], "Picamera2", StampedCamera)
    from koipond import config
    from koipond.camera import CameraWorker
    from koipond.geometry import Mapper
    from koipond.tracker import SharedDetections

    cfg = config.load("/nonexistent")
    shared = SharedDetections()
    w = CameraWorker(cfg["camera"], Mapper((640, 480), (960, 540)), shared)
    w.check.hold_exposure(True)
    w.check.time_frames(True)
    w.start()
    deadline = time.monotonic() + 3
    frames = []
    while time.monotonic() < deadline and (shared.snapshot()[1] == 0 or len(frames) < 3):
        frames += shared.take_lag_frames()
        time.sleep(0.02)
    w.stop()
    w.join(2)
    age = shared.snapshot()[1] - shared.captured
    assert 0.025 < age < 0.5, "the points carry when their picture was taken"
    assert len(frames) >= 3
    small, stamp, exposure = frames[0]
    assert small.shape == (120, 160) and exposure == 0.008 and abs(time.monotonic() - stamp) < 3


def test_no_timing_pictures_unless_the_exposure_is_held(monkeypatch):
    install_fakes(monkeypatch)
    monkeypatch.setattr(sys.modules["picamera2"], "Picamera2", StampedCamera)
    from koipond import config
    from koipond.camera import CameraWorker
    from koipond.geometry import Mapper
    from koipond.tracker import SharedDetections

    cfg = config.load("/nonexistent")
    shared = SharedDetections()
    w = CameraWorker(cfg["camera"], Mapper((640, 480), (960, 540)), shared)
    w.check.time_frames(True)                      # (but the alignment check isn't running)
    w.start()
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline and shared.snapshot()[1] == 0:
        time.sleep(0.02)
    time.sleep(0.2)
    w.stop()
    w.join(2)
    assert shared.take_lag_frames() == []


def test_a_bad_capture_time_is_taken_as_now():
    from koipond.tracker import SharedDetections
    s = SharedDetections()
    s.publish([], "ai", captured=time.monotonic() - 5000)     # (another clock)
    assert abs(s.captured - time.monotonic()) < 0.1
    s.publish([], "ai", captured=time.monotonic() + 3)        # (the future)
    assert abs(s.captured - time.monotonic()) < 0.1


class PictureIMX500(FakeIMX500):
    """The projected picture as the stock detector sees it from above: a TV round the whole frame,
    and the same box as a cat, just over the threshold - plus one real person."""

    def get_outputs(self, md, add_batch=False):
        boxes = np.array([[0.02, 0.02, 0.98, 0.98], [0.03, 0.02, 0.97, 0.98], [0.4, 0.45, 0.6, 0.55]], np.float32)
        scores = np.array([0.5, 0.42, 0.8], np.float32)
        classes = np.array([71, 16, 0], np.float32)
        return [boxes[None], scores[None], classes[None]]


def test_the_picture_seen_as_a_cat_is_learned_and_left_out(monkeypatch, tmp_path):
    install_fakes(monkeypatch)
    sys.modules["picamera2.devices"].IMX500 = PictureIMX500
    import json

    from koipond import config, datalog, fixtures
    from koipond.camera import CameraWorker
    from koipond.geometry import Mapper
    from koipond.tracker import SharedDetections

    monkeypatch.setattr(fixtures, "TAU", 0.3)
    monkeypatch.setattr(fixtures, "SETTLE", 0.3)
    cfg = config.load("/nonexistent")
    dlog = datalog.DataLog(cfg["datalog"], tmp_path)
    shared = SharedDetections()
    w = CameraWorker(cfg["camera"], Mapper((640, 480), (960, 540)), shared, dlog=dlog, dcfg=cfg["datalog"])
    w.start()
    seen = []
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        pts = shared.snapshot()[0]
        seen.append(sorted(p[3] for p in pts))
        if len(seen) > 5 and seen[-1] == [0] and time.monotonic() > deadline - 2:
            break
        time.sleep(0.02)
    w.stop()
    w.join(2)
    dlog.close()
    assert [0, 16] in seen          # at first the "cat" counts (nothing learned yet)
    assert seen[-1] == [0]          # then only the person
    det = [json.loads(line) for line in open(next(tmp_path.glob("detections-*.jsonl")))]
    last = {d["c"]: d for d in det[-1]["det"]}
    assert last[16]["use"] is False and last[16]["fx"] == 1 and last[0]["use"] is True
    fx = [json.loads(line) for p in tmp_path.glob("camera-*.jsonl") for line in open(p)]
    assert any(r["type"] == "fixture" and r["cls"] == 71 for r in fx), fx


def test_fixtures_can_be_turned_off(monkeypatch):
    install_fakes(monkeypatch)
    sys.modules["picamera2.devices"].IMX500 = PictureIMX500
    from koipond import config, fixtures
    from koipond.camera import CameraWorker
    from koipond.geometry import Mapper
    from koipond.tracker import SharedDetections

    monkeypatch.setattr(fixtures, "TAU", 0.1)
    monkeypatch.setattr(fixtures, "SETTLE", 0.1)
    cfg = config.load("/nonexistent")
    cfg["camera"]["ignore_fixtures"] = False
    shared = SharedDetections()
    w = CameraWorker(cfg["camera"], Mapper((640, 480), (960, 540)), shared)
    w.start()
    time.sleep(1.2)
    pts = shared.snapshot()[0]
    w.stop()
    w.join(2)
    assert sorted(p[3] for p in pts) == [0, 16]


class ScriptIMX500(FakeIMX500):
    """Detections from a script: script(seconds since the first frame) -> [(box yxyx, score, class)]."""
    script = staticmethod(lambda t: [])
    t0 = None

    def get_outputs(self, md, add_batch=False):
        now = time.monotonic()
        if ScriptIMX500.t0 is None:
            ScriptIMX500.t0 = now
        dets = self.script(now - ScriptIMX500.t0) or [([0, 0, 0.01, 0.01], 0.01, 61)]
        boxes = np.array([d[0] for d in dets], np.float32)
        scores = np.array([d[1] for d in dets], np.float32)
        classes = np.array([d[2] for d in dets], np.float32)
        return [boxes[None], scores[None], classes[None]]


def run_script(monkeypatch, script, seconds, cfg_change=None, during=None):
    install_fakes(monkeypatch)
    ScriptIMX500.t0 = None
    monkeypatch.setattr(ScriptIMX500, "script", staticmethod(script))
    sys.modules["picamera2.devices"].IMX500 = ScriptIMX500
    from koipond import config, fixtures
    from koipond.camera import CameraWorker
    from koipond.geometry import Mapper
    from koipond.tracker import SharedDetections

    monkeypatch.setattr(fixtures, "TAU", 0.2)
    monkeypatch.setattr(fixtures, "SETTLE", 0.3)
    cfg = config.load("/nonexistent")
    if cfg_change:
        cfg_change(cfg)
    shared = SharedDetections()
    w = CameraWorker(cfg["camera"], Mapper((640, 480), (960, 540)), shared)
    w.start()
    seen = []
    start = time.monotonic()
    end = start + seconds
    while time.monotonic() < end:
        if during:
            during(w, shared, time.monotonic() - start)
        seen.append(sorted(p[3] for p in shared.snapshot()[0]))
        time.sleep(0.02)
    w.stop()
    w.join(2)
    return seen


PERSON = [0.4, 0.45, 0.6, 0.55]


def test_someone_seen_clearly_stays_at_a_lower_score(monkeypatch):
    seen = run_script(monkeypatch, lambda t: [(PERSON, 0.5 if t < 0.3 else 0.3, 0)], 1.2)
    assert seen[-1] == [0] and seen[-5:] == [[0]] * 5


def test_a_lower_score_alone_starts_nobody(monkeypatch):
    seen = run_script(monkeypatch, lambda t: [(PERSON, 0.3, 0)], 1.0)
    assert all(s == [] for s in seen)


def test_the_lower_score_can_be_turned_off(monkeypatch):
    def same(cfg):
        cfg["camera"]["keep_threshold"] = cfg["camera"]["threshold"]
    seen = run_script(monkeypatch, lambda t: [(PERSON, 0.5 if t < 0.3 else 0.3, 0)], 1.2, same)
    assert seen[-1] == []


def test_nobody_is_kept_on_something_that_stays_put(monkeypatch):
    # a bag that reads as 0.3 of a person; someone stood there clearly for a moment, then left
    bag = [0.1, 0.3, 0.4, 0.5]

    def script(t):
        d = [(bag, 0.5, 30)]
        if t > 0.8:
            d.append((bag, 0.45 if t < 1.0 else 0.3, 0))
        return d
    seen = run_script(monkeypatch, script, 1.8)
    assert [0] in seen                 # the person who stood there counted
    assert seen[-1] == []              # the bag doesn't keep their place


def test_a_weak_second_box_round_someone_is_not_published(monkeypatch):
    beside = [0.42, 0.47, 0.62, 0.58]               # overlapping the person's box, a little off
    seen = run_script(monkeypatch, lambda t: [(PERSON, 0.5, 0), (beside, 0.3, 0)], 1.0)
    assert seen[-1] == [0] and all(len(s) <= 1 for s in seen)


def test_test_camera_says_used_the_way_the_pond_does(monkeypatch, tmp_path, capsys):
    install_fakes(monkeypatch)
    sys.modules["picamera2.devices"].IMX500 = PictureIMX500
    from koipond import app, fixtures
    monkeypatch.setattr(fixtures, "TAU", 0.2)
    monkeypatch.setattr(fixtures, "SETTLE", 0.3)
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    app.test_camera(types.SimpleNamespace(config="/nonexistent", seconds=2))
    out = capsys.readouterr().out
    assert "learned something that stays put" in out
    last = out.strip().splitlines()[-3:]       # the last frame printed: the TV, the "cat", the person
    assert any("USED class=  0" in line for line in last), last
    assert any("PICT class= 16" in line for line in last), last
    assert not any("USED class= 16" in line for line in last), last



def test_the_pond_can_tune_the_threshold_for_people_only(monkeypatch):
    """A person at 0.379 and a cat at 0.379 (config threshold 0.40): neither counts. Once the pond
    lowers the people threshold to 0.35 (the NoIR agreed they were people: referee.py) the person
    counts and the cat still doesn't; and the camera sends everyone it saw, with their scores."""
    CAT = [0.1, 0.1, 0.25, 0.25]
    got = {}

    def during(w, shared, t):
        if t > 0.6:
            w.check.set_person_threshold(0.35)
        got["cands"] = list(shared.candidates)

    seen = run_script(monkeypatch, lambda t: [(PERSON, 0.379, 0), (CAT, 0.379, 16)], 1.4, during=during)
    assert seen[10] == []
    assert seen[-1] == [0]
    assert sorted(c[2] for c in got["cands"]) == [0, 16] and all(c[3] == pytest.approx(0.379) for c in got["cands"])


def test_lens_samples_are_taken_with_nobody_in_the_picture(monkeypatch):
    from koipond import camera
    monkeypatch.setattr(camera, "LENS_EVERY", 0.3)
    monkeypatch.setattr(camera, "LENS_FIRST", 0.0)
    got = []

    def during(w, shared, t):
        got.extend(shared.take_lens())
    run_script(monkeypatch, lambda t: [] if t < 0.8 else [(PERSON, 0.6, 0)], 1.6, during=during)
    assert 2 <= len(got) <= 4                    # (every 0.3 s while the floor was empty, then none)
    detail, contrast, mean = got[0]
    assert detail >= 0 and contrast >= 0 and 0 <= mean <= 255     # (the stand-in camera's picture is blank)
