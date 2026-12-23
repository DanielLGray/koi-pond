"""Drawing people where they'll be (lag + prediction), how tall they are, and the glare shield."""
import math
import os
import sys
import types

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame  # noqa: E402

from koipond.aligncheck import AlignCheck  # noqa: E402
from koipond.geometry import Mapper, apply, camera_pose, foot_point, standing_height  # noqa: E402
from koipond.glare import GlareShield  # noqa: E402
from koipond.lag import Lag  # noqa: E402
from koipond.tracker import PeopleTracker  # noqa: E402

CAM = (640, 480)
POND = (960, 540)
PER_M = 400.0                     # pond pixels per metre in these rooms


# ----------------------------------------------------------------------------- a simulated camera
def _look(cam_m, target_m):
    f = 320 / math.tan(math.radians(33))
    K = np.array([[f, 0, 320], [0, f, 240], [0, 0, 1.0]])
    C = np.asarray(cam_m, float) * PER_M
    z = np.asarray(target_m, float) * PER_M - C
    z /= np.linalg.norm(z)
    x = np.cross(z, [0, -1, 0.0])
    x /= np.linalg.norm(x)
    R = np.vstack([x, np.cross(z, x), z])
    t = -R @ C
    P = K @ np.column_stack([R, t])
    H = np.linalg.inv(P[:, [0, 1, 3]])
    return P, H / H[2, 2]


def _box(P, feet_m, tall_m, half=(0.12, 0.08)):
    pts = []
    for dz in np.linspace(0, tall_m, 9):
        for dx in (-half[0], half[0]):
            for dy in (-half[1], half[1]):
                X = np.array([feet_m[0] + dx, feet_m[1] + dy, dz, 1 / PER_M]) * PER_M
                p = P @ X
                pts.append(p[:2] / p[2])
    pts = np.array(pts)
    (x0, y0), (x1, y1) = pts.min(0), pts.max(0)
    return (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0


@pytest.mark.parametrize("cam,target", [([1.2, -1.0, 2.4], [1.2, 1.2, 0.0]), ([0.2, 0.7, 2.6], [1.6, 0.7, 0.0])])
def test_how_tall_someone_is_from_a_camera_at_an_angle(cam, target):
    P, H = _look(cam, target)
    pose = camera_pose(H, CAM)
    for feet, tall in (((1.2, 0.9), 1.0), ((1.6, 0.5), 0.85), ((1.8, 1.0), 1.25)):
        box = _box(P, feet, tall)
        assert 0 < box[0] - box[2] / 2 and box[0] + box[2] / 2 < 640 and 0 < box[1] - box[3] / 2 < 480
        fp = foot_point(H, pose, box, 0.1 * PER_M)
        h = standing_height(pose, box, fp, CAM, radius=0.1 * PER_M) / PER_M
        assert abs(h - tall) < 0.15 * tall, (feet, tall, h)


def test_no_height_right_under_the_camera_or_with_the_head_cut_off():
    P, H = _look([1.2, 0.7, 2.4], [1.21, 0.71, 0.0])         # straight down
    pose = camera_pose(H, CAM)
    box = _box(P, (1.2, 0.7), 1.0)
    assert standing_height(pose, box, apply(H, box[0], box[1]), CAM) == 0.0
    P, H = _look([1.2, -1.0, 2.4], [1.2, 1.2, 0.0])
    pose = camera_pose(H, CAM)
    cx, cy, bw, bh = _box(P, (1.2, 0.9), 1.0)
    cut = (cx, cy, bw, bh)
    # pretend the picture ended just above their shoulders
    assert standing_height(pose, cut, foot_point(H, pose, cut, 40), (640, int(cy - bh / 2) + 1)) == 0.0


# ----------------------------------------------------------------------------- prediction
def test_a_runner_is_drawn_ahead_and_someone_standing_isnt():
    tr = PeopleTracker(still_speed=40.0)
    t, v = 0.0, 600.0                                         # px/s: a child running
    for i in range(30):
        t = i / 15
        tr.update([(100 + v * t, 200, 30), (500, 900, 30)], t, lag=0.1)
    runner = min(tr.people, key=lambda p: p.fy)
    still = max(tr.people, key=lambda p: p.fy)
    captured = 100 + v * t                                    # (each picture was taken 0.1 s before)
    assert captured - runner.fx > 30, "the smoothing trails behind too"
    ahead = 0.05 + tr.smoothing_lag(1 / 15)                   # projector 50 ms
    tr.predict(t, ahead)
    target = captured + v * (0.1 + 0.05)                      # where they are when the light lands
    assert abs(runner.x - target) < 0.1 * abs(target - runner.fx), (runner.x, target, runner.fx)
    assert (still.x, still.y) == (still.fx, still.fy), "someone standing still doesn't wobble"
    tr.predict(t + 5, ahead, limit=0.25)                      # long gone: no further than the limit
    assert runner.x - runner.fx <= runner.vx * 0.25 + 1e-6


def test_lag_settings_and_measurement(tmp_path):
    lag = Lag({"display_ms": 0.0, "extra_ms": 0.0}, tmp_path)
    assert lag.display == 0.05, "50 ms until it's been measured"
    lag.save_measured(83.0)
    assert Lag({"display_ms": 0.0}, tmp_path).display == pytest.approx(0.083)
    assert Lag({"display_ms": 120.0}, tmp_path).display == pytest.approx(0.12), "the config wins"
    for k in range(40):
        lag.camera_result(k / 15)
    assert lag.interval == pytest.approx(1 / 15, rel=0.05)
    assert lag.ahead(0.04) == pytest.approx(0.083 + lag.drawing + 0.04)


class TimedCamera:
    """The check's camera, with a projector that shows each frame `delay` seconds after it's handed
    over, a 30 fps rolling shutter and the camera's own timestamps."""

    def __init__(self, H, align, delay, period=1 / 30, exposure=0.010):
        self.Hinv = np.linalg.inv(np.asarray(H, dtype=np.float64))
        self.align, self.delay, self.period, self.exposure = align, delay, period, exposure
        self.frames, self.lags = {}, []
        self.lock = types.SimpleNamespace(value=0)
        self.timing = False
        self.n = 0
        self.t = 0.0
        self.next_frame = None
        self.shown = {}                       # dot index -> when it was handed to the projector

    def hold_exposure(self, on):
        self.lock.value = int(on)

    def time_frames(self, on):
        self.timing = on

    def send_homography(self, H):
        pass

    def _dot(self):
        r = self.align.run
        if not r or r["phase"] != "dot" or r["i"] >= len(self.align.targets):
            return None
        return r["i"], apply(self.Hinv, *self.align.targets[r["i"]])

    def _level(self, ts, row_frac):
        d = self._dot()
        if d is None or d[0] not in self.shown:
            return 0.0
        on = self.shown[d[0]] + self.delay
        start = ts + row_frac * 0.8 * self.period
        return float(np.clip((start + self.exposure - on) / self.exposure, 0, 1))

    def picture(self, ts, small=False):
        k = 4 if small else 1
        img = np.full((480 // k, 640 // k), 20, np.uint8)
        d = self._dot()
        if d is not None:
            cx, cy = d[1]
            lv = self._level(ts, cy / 480)
            ys, xs = np.ogrid[0:480 // k, 0:640 // k]
            img[(xs - cx / k) ** 2 + (ys - cy / k) ** 2 <= (10 / k) ** 2] = int(20 + 200 * lv)
        return img

    def advance(self, t):
        if self.next_frame is None:
            self.next_frame = t
        while self.next_frame <= t:
            if self.timing and self.lock.value:
                self.lags.append((self.picture(self.next_frame, True), self.next_frame, self.exposure))
            self.next_frame += self.period
        self.t = t

    def request(self):
        self.n += 1
        self.frames[self.n] = self.picture(self.t)
        return self.n

    def take_check_frame(self, rid):
        return self.frames.pop(rid, None)

    def take_lag_frames(self):
        out, self.lags = self.lags, []
        return out


@pytest.mark.parametrize("delay", [0.045, 0.110])
def test_the_alignment_check_times_the_projector(delay):
    P, H = _look([1.2, -1.0, 2.4], [1.2, 1.2, 0.0])
    a = AlignCheck(None, None, Mapper(CAM, POND, H), POND, {"tolerance": 0.015}, None)
    cam = TimedCamera(H, a, delay)
    a.link = a.shared = cam
    canvas = pygame.Surface(POND)
    t = 1000.0
    a.start(t)
    res = None
    while a.active and t < 1040:
        t += 1 / 60
        cam.advance(t)
        res = a.step(t, 0)
        if res:
            break
        a.draw(canvas)
        a.presented(t)
        r = a.run
        if r and r["shown"] is not None:
            cam.shown.setdefault(r["i"], r["shown"])
    assert res and res["ok"] and res["seen"] == 12
    assert res["lag_samples"] >= 8
    assert abs(res["display_lag_ms"] - delay * 1000) < 15, res["display_lag_ms"]


def test_no_timing_without_the_cameras_timestamps():
    """An older camera link (no small pictures): the check still works, just untimed."""
    P, H = _look([1.2, -1.0, 2.4], [1.2, 1.2, 0.0])
    a = AlignCheck(None, None, Mapper(CAM, POND, H), POND, {"tolerance": 0.015}, None)
    cam = TimedCamera(H, a, 0.05)
    cam.take_lag_frames = None             # (what an older camera link looks like to the check)
    a.link = a.shared = cam
    canvas = pygame.Surface(POND)
    t = 1000.0
    a.start(t)
    res = None
    while a.active and t < 1040:
        t += 1 / 60
        cam.advance(t)
        res = a.step(t, 0) or res
        a.draw(canvas)
        a.presented(t)
        if a.run and a.run["shown"] is not None:
            cam.shown.setdefault(a.run["i"], a.run["shown"])
    assert res and res["ok"] and "display_lag_ms" not in res


# ----------------------------------------------------------------------------- the glare shield
def _shield(cfg=None, cam=([1.2, -0.25, 1.68], [1.2, 0.8, 0.0])):
    _, H = _look(*cam)
    m = Mapper(CAM, POND, H)
    return GlareShield(dict({"enabled": True}, **(cfg or {})), {"height_m": cam[0][2], "hfov": 66.0}, m, POND), m


def person(x, y, cls=0, h=0.0, kind="kid", vx=0.0, vy=0.0):
    return types.SimpleNamespace(x=x, y=y, cls=cls, height_m=h, kind=kind, vx=vx, vy=vy)


def test_the_shield_covers_where_the_heads_light_would_land():
    g, _ = _shield({"projector_out_m": 0.46})
    (lx, ly), hp, per_m = g.geometry()
    assert per_m == pytest.approx(PER_M, rel=0.02) and hp == pytest.approx(1.68 * PER_M, rel=0.02)
    assert ly == pytest.approx(-0.25 * PER_M + 0.46 * PER_M, abs=8), "out from the wall by the arm's length"
    p = person(480, 270, h=1.0)
    patches = g.update([p])
    assert len(patches) >= 3
    # each circle is on the line from the projector through the child, at the right distance
    for zm in (0.75, 1.1 * 1.0 + 0.03):
        k = hp / (hp - zm * per_m)
        want = (lx + (p.x - lx) * k, ly + (p.y - ly) * k)
        assert min(math.hypot(cx - want[0], cy - want[1]) for cx, cy, _ in patches) < 0.08 * per_m
    assert all(abs(cx - 480) < 1 for cx, _, _ in patches), "straight out from the projector"
    assert patches[-1][2] > patches[0][2], "the higher, the bigger"


@pytest.mark.parametrize("cls", [0, -1, 101, 102])
def test_gameplay_mode_never_moves_the_glare_mask(cls, tmp_path):
    from koipond import config
    from koipond.people import Kinds
    from koipond.tracker import Person

    g, _ = _shield({"projector_at": [.5, .5]}, ([1.2, .675, 2.4], [1.21, .685, 0]))
    (lx, ly), hp, per_m = g.geometry()
    p = Person(1, lx + .6 * per_m, ly, 30, 0, cls, .12, 0)
    kinds = Kinds(config.DEFAULTS["people"], tmp_path, "ai")
    original = g.update([p])
    for mode in ("adult", "kid", "auto"):
        kinds.set_mode(mode)
        kinds.classify([p])
        patches = g.update([p])
        assert patches == original
        if cls != 102:
            eye_x = lx + (p.x - lx) * hp / (hp - .9 * per_m)
            assert any(math.hypot(x-eye_x, y-ly) <= r for x, y, r in patches)
    if cls in (0, -1):
        assert g.heights(p) == (.70, 1.95)
    p.height_m = 1.0
    assert g.heights(p) == pytest.approx((.75, 1.13))


def test_no_shield_for_the_mouse_a_ball_or_a_head_above_the_lens():
    g, _ = _shield()
    assert g.update([person(480, 270, cls=-2), person(480, 270, cls=36)]) == []
    assert g.update([person(480, 270, h=1.9)]) == [], "taller than the projector is high: can't be lit"
    near = g.update([person(480, 40, kind="adult")])
    assert all(cy > 40 for _, cy, _ in near), "a grown-up right by the projector: only beyond them, if at all"


def test_runners_get_a_bigger_patch_and_no_calibration_no_shield():
    g, m = _shield()
    still = g.update([person(480, 150, h=1.0)])
    fast = g.update([person(480, 150, h=1.0, vx=900.0)])
    assert still and fast[0][2] > still[0][2]
    m.calibrated = False
    assert g.update([person(480, 150, h=1.0)]) == []


def test_the_projector_can_be_placed_outright():
    g, _ = _shield({"projector_at": [0.5, 0.5], "projector_height_m": 2.4})
    (lx, ly), hp, per_m = g.geometry()
    assert (lx, ly) == (480, 270) and hp == pytest.approx(2.4 * per_m)
    pts = g.update([person(480 + per_m * 0.5, 270, h=1.0)])
    assert all(cx > 480 + per_m * 0.5 for cx, _, _ in pts)


def test_drawn_black_or_as_red_rings_in_the_floor_test():
    g, _ = _shield()
    g.update([person(480, 150, h=1.0)])
    cx, cy, r = g.patches[0]
    surf = pygame.Surface(POND)
    surf.fill((200, 200, 200))
    g.draw(surf)
    assert surf.get_at((int(cx), int(cy)))[:3] == (0, 0, 0)
    surf.fill((200, 200, 200))
    g.draw(surf, show=True)
    assert surf.get_at((int(cx), int(cy)))[:3] != (0, 0, 0), "rings, not filled in"
    assert any(surf.get_at((int(cx + dx), int(cy)))[:3] == (255, 40, 40) for dx in range(int(r) - 3, int(r) + 3))
