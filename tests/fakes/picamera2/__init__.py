"""A stand-in for picamera2, for tests on machines without a camera.

FAKE_CAMERA_CRASH_AFTER=N makes the process die hard after N frames (like a libcamera crash).
FAKE_CAMERA_HANG_AFTER=N makes the next capture block for ever after N frames (a libcamera hang)."""
import os
import time

import numpy as np

_frames = 0


def _tick():
    global _frames
    _frames += 1
    limit = int(os.environ.get("FAKE_CAMERA_CRASH_AFTER", "0") or 0)
    if limit and _frames >= limit:
        os._exit(9)
    hang = int(os.environ.get("FAKE_CAMERA_HANG_AFTER", "0") or 0)
    if hang and _frames >= hang:
        while True:
            time.sleep(3600)
    time.sleep(0.01)


MD = {"Lux": 123.4, "ExposureTime": 10000, "AnalogueGain": 2.0, "ColourTemperature": 4100}


def _md():
    """The metadata, with the camera's own timestamp (the kernel's monotonic clock, in ns)."""
    return dict(MD, SensorTimestamp=time.monotonic_ns() - 20_000_000)


class _Request:
    def get_metadata(self):
        return _md()

    def make_array(self, stream):
        return np.full((720, 640), 90, np.uint8)

    def release(self):
        pass


class Picamera2:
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
        _tick()
        return _md()

    def capture_array(self, stream):
        _tick()
        return np.zeros((720, 640), np.uint8)

    def capture_request(self):
        _tick()
        return _Request()

    def set_controls(self, c):
        pass

    def stop(self):
        pass

    def close(self):
        pass
