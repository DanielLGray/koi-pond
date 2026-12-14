"""Exercise the camera thread against a fake picamera2 / IMX500 (no hardware needed)."""
import os
import sys
import time
import types

import numpy as np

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

    def set_controls(self, c):
        pass

    def stop(self):
        pass

    def close(self):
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
    x, y, r = pts[0]
    assert abs(x - 480) < 2 and abs(y - 270) < 2 and 25 <= r <= 160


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
