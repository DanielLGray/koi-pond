"""Tests that run anywhere (no camera or projector needed): python3 -m pytest tests"""
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SDL_VIDEODRIVER"] = "dummy"

from koipond import geometry  # noqa: E402
from koipond.camera import MotionDetector  # noqa: E402
from koipond.tracker import PeopleTracker  # noqa: E402

TRUE_H = np.array([[1.31, 0.08, 52.0], [-0.05, 1.22, 18.0], [0.00011, -0.00007, 1.0]])


def test_homography_recovers_known_mapping():
    rng = np.random.default_rng(1)
    cam = rng.uniform(0, 640, size=(12, 2))
    pond = np.array([geometry.apply(TRUE_H, x, y) for x, y in cam])
    H = geometry.find_homography(cam, pond)
    assert max(geometry.reprojection_errors(H, cam, pond)) < 1e-6
    x, y = geometry.apply(H, 320, 240)
    tx, ty = geometry.apply(TRUE_H, 320, 240)
    assert abs(x - tx) < 1e-6 and abs(y - ty) < 1e-6


def test_mapper_save_load_and_rescale(tmp_path):
    m = geometry.Mapper((640, 480), (960, 540), TRUE_H)
    p = tmp_path / "cal.json"
    m.save(p, {"rms_error_px": 1.0})
    same = geometry.Mapper.load(p, (640, 480), (960, 540))
    assert same.calibrated
    assert np.allclose(same.to_pond(100, 100), m.to_pond(100, 100))
    # Canvas doubled -> pond coords double
    big = geometry.Mapper.load(p, (640, 480), (1920, 1080))
    assert np.allclose(big.to_pond(100, 100), np.multiply(m.to_pond(100, 100), 2))
    missing = geometry.Mapper.load(tmp_path / "nope.json", (640, 480), (960, 540))
    assert not missing.calibrated
    assert np.allclose(missing.to_pond(640, 480), (960, 540))


def test_tracker_stillness_and_expiry():
    t = PeopleTracker(keep=0.5)
    now = 0.0
    for i in range(30):  # walking
        now += 0.066
        people = t.update([(100 + i * 10, 200, 40)], now)
    assert len(people) == 1 and people[0].travel > 100
    walking_since = people[0].still_since
    for _ in range(40):  # standing still
        now += 0.066
        people = t.update([(390, 200, 40)], now)
    assert now - people[0].still_since > 1.5 and people[0].still_since >= walking_since
    now += 1.0
    assert t.expire(now) == []


def test_tracker_two_people_keep_ids():
    t = PeopleTracker()
    a = t.update([(100, 100, 30), (600, 300, 30)], 0.0)
    ids = {round(p.x): p.pid for p in a}
    b = t.update([(605, 302, 30), (102, 99, 30)], 0.07)
    assert {p.pid for p in b} == set(ids.values()) and len(b) == 2


def test_motion_detector_finds_moving_blob():
    md = MotionDetector(threshold=20, min_cells=2)
    frame = np.full((480, 640), 40, np.uint8)
    assert md.points(frame) == []
    for _ in range(3):
        md.points(frame)
    moved = frame.copy()
    moved[200:300, 400:480] = 200  # something bright enters
    pts = md.points(moved)
    assert len(pts) == 1
    cx, cy = pts[0][:2]
    assert 380 < cx < 500 and 180 < cy < 320


def test_motion_detector_ignores_global_change():
    md = MotionDetector()
    md.points(np.full((480, 640), 40, np.uint8))
    assert md.points(np.full((480, 640), 200, np.uint8)) == []


class FakeRig:
    """A pretend camera looking at the pond through a known homography."""

    size = (640, 480)

    def __init__(self, display, H_cam_to_pond):
        self.display = display
        self.H = H_cam_to_pond
        ys, xs = np.mgrid[0:480, 0:640]
        w = self.H[2, 0] * xs + self.H[2, 1] * ys + self.H[2, 2]
        self.px = ((self.H[0, 0] * xs + self.H[0, 1] * ys + self.H[0, 2]) / w).astype(int)
        self.py = ((self.H[1, 0] * xs + self.H[1, 1] * ys + self.H[1, 2]) / w).astype(int)

    def gray(self):
        import pygame
        arr = pygame.surfarray.array3d(self.display.canvas).mean(axis=2).T  # (h, w)
        h, w = arr.shape
        ok = (self.px >= 0) & (self.px < w) & (self.py >= 0) & (self.py < h)
        out = np.full((480, 640), 15.0)
        out[ok] = arr[self.py[ok], self.px[ok]] * 0.8 + 15
        return out.astype(np.uint8)

    def lock_exposure(self):
        pass

    def unlock_exposure(self):
        pass


def test_calibration_end_to_end(tmp_path, monkeypatch):
    from koipond import calibrate
    from koipond.display import Display

    monkeypatch.setattr(calibrate.time, "sleep", lambda s: None)
    monkeypatch.setattr(calibrate, "_wait", lambda d, r, s: None)
    display = Display((960, 540), headless=True)
    # Camera sees a bit more than the projection, slightly rotated.
    a = math.radians(4)
    H = np.array([[1.7 * math.cos(a), -1.7 * math.sin(a), -60], [1.7 * math.sin(a), 1.7 * math.cos(a), -110], [0, 0, 1]])
    rig = FakeRig(display, H)
    out = tmp_path / "calibration.json"
    rms, n = calibrate.run(display, rig, out)
    display.close()
    assert n >= 10 and rms < 3.0
    m = geometry.Mapper.load(out, (640, 480), (960, 540))
    for x, y in [(100, 100), (320, 240), (500, 400)]:
        assert np.allclose(m.to_pond(x, y), geometry.apply(H, x, y), atol=4)


def test_pond_renders_and_reacts():
    import pygame
    from koipond import config
    from koipond.pond import Pond
    from koipond.tracker import Person

    pygame.display.init()
    surf = pygame.Surface((960, 540))
    for style in ("water", "dark"):
        cfg = config.load("/nonexistent")
        cfg["pond"]["style"] = style
        pond = Pond((960, 540), cfg, seed=7)
        f = pond.fish[0]
        p = Person(1, f.x + 30, f.y, 40, 0.0)
        p.vx = 200.0
        for i in range(10):
            pond.update(1 / 30, [p], i / 30)
            pond.draw(surf)
        assert pond.ripples, "a new person should make a splash"
        assert f.fear > 0.3, "the nearest fish should be scared"


def test_tracker_holds_a_motion_detected_person_who_stops():
    """Motion detection loses someone the moment they stand still - which is how you call the koi."""
    tr = PeopleTracker(hold_still=20.0, area=(960, 540))
    t = 0.0
    for i in range(20):                       # walks in and slows to a stop
        t += 0.1
        tr.update([(300 + 60 / (i + 1), 270, 40, -1)], t)
    for _ in range(100):                      # 10 s with no detections at all
        t += 0.1
        people = tr.update([], t)
    assert len(people) == 1 and t - people[0].still_since > 9
    tr.update([(320, 270, 40, -1)], t + 0.1)  # sways: seen again, same person
    assert len(tr.people) == 1 and not tr.departed
    # AI detections (and anyone near the edge, or moving) expire as before
    tr2 = PeopleTracker(hold_still=20.0, area=(960, 540))
    tr2.update([(300, 270, 40, 0)], 0.0)
    tr2.update([(10, 270, 40, -1)], 0.0)
    assert tr2.update([], 2.0) == []
