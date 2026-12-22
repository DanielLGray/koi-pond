"""Staying lined up: feet under boxes seen from the ceiling, a camera that gets knocked, and the
dot check that realigns camera and picture when the floor is empty."""
import math
import os
import sys
import time
import types

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from koipond import camera, geometry  # noqa: E402
from koipond.aligncheck import AlignCheck, save_mapping  # noqa: E402
from koipond.geometry import Mapper, apply, camera_nadir, feet_factor  # noqa: E402
from koipond.tracker import SharedDetections  # noqa: E402

CAM, POND = (640, 480), (960, 540)


# ----------------------------------------------------------------------------- a pretend room
def _rot(axis, deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return {"x": np.array([[1, 0, 0], [0, c, -s], [0, s, c]]),
            "y": np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]]),
            "z": np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])}[axis]


class Room:
    """A camera over a floor whose coordinates are pond pixels (x, y, height up). project() gives
    camera pixels; H is the true camera -> pond mapping for the floor."""

    def __init__(self, at=(480.0, 270.0, 1000.0), tilt=8.0, turn=5.0, mirror=False, hfov=66.0):
        f = (CAM[0] / 2) / math.tan(math.radians(hfov) / 2)
        self.K = np.array([[f, 0, CAM[0] / 2], [0, f, CAM[1] / 2], [0, 0, 1.0]])
        down = np.array([[1, 0, 0], [0, -1, 0], [0, 0, -1.0]])
        self.R = _rot("x", tilt) @ _rot("z", turn) @ down
        self.C = np.array(at, dtype=np.float64)
        self.S = np.diag([-1.0, 1, 1]) if mirror else np.eye(3)

    def project(self, x, y, z=0.0):
        w = self.S @ np.array([x, y, z])
        p = self.K @ (self.R @ (w - self.S @ self.C))
        return p[0] / p[2], p[1] / p[2]

    @property
    def H(self):
        G = self.K @ np.column_stack([self.R @ self.S[:, 0], self.R @ self.S[:, 1], -self.R @ (self.S @ self.C)])
        H = np.linalg.inv(G)
        return H / H[2, 2]


def test_the_point_under_the_camera_comes_out_of_the_calibration():
    for mirror in (False, True):
        for tilt in (0, 12, 25):
            room = Room(at=(300.0, 200.0, 900.0), tilt=tilt, mirror=mirror)
            n = camera_nadir(room.H, CAM)
            assert n is not None
            assert abs(n[0] - 300) < 1 and abs(n[1] - 200) < 1 and abs(n[2] - 900) < 1


def test_no_point_under_the_camera_for_a_mapping_that_isnt_a_camera():
    assert camera_nadir(np.diag([5.0, 0.2, 1]), CAM) is None
    assert camera_nadir([[0, 0, 0], [0, 0, 0], [0, 0, 0]], CAM) is None


def test_feet_factor():
    assert feet_factor(0, 2.4) == 1.0
    assert 0.7 < feet_factor(1.0, 2.4) < 0.76          # a toddler under a 2.4 m camera
    assert feet_factor(1.7, 2.4) < feet_factor(1.0, 2.4)
    assert feet_factor(9.0, 2.4) > 0                   # (never past the camera)


def _box_centre(room, fx, fy, height, width=60.0):
    """The camera box round a standing person (a cylinder of pond-pixel size), as its centre."""
    pts = []
    for z in np.linspace(0, height, 6):
        for a in np.linspace(0, 2 * math.pi, 12, endpoint=False):
            pts.append(room.project(fx + width / 2 * math.cos(a), fy + width / 2 * math.sin(a), z))
    pts = np.array(pts)
    return (pts[:, 0].min() + pts[:, 0].max()) / 2, (pts[:, 1].min() + pts[:, 1].max()) / 2


def test_feet_go_back_under_a_toddler_seen_from_the_ceiling():
    # camera 2.4 m up = 1000 pond px, so a 1 m toddler is ~417 px tall
    room = Room(at=(480.0, 270.0, 1000.0), tilt=6.0)
    worker = camera.CameraWorker({"feet_fix": True, "height_m": 2.4, "hfov": 66.0},
                                 Mapper(CAM, POND, room.H), SharedDetections())
    before, after = [], []
    for fx, fy in ((120, 80), (850, 120), (100, 480), (820, 460), (480, 100)):
        cx, cy = _box_centre(room, fx, fy, 417.0)
        x, y = worker.mapper.to_pond(cx, cy)
        before.append(math.hypot(x - fx, y - fy))
        x, y = worker._feet(x, y, camera.KID)
        after.append(math.hypot(x - fx, y - fy))
    assert max(before) > 80, before                # the lean: ~20+ cm out at the edges
    assert max(after) < 0.3 * max(before), (before, after)


def test_feet_fix_can_be_turned_off_and_needs_a_calibration():
    room = Room()
    w = camera.CameraWorker({"feet_fix": False}, Mapper(CAM, POND, room.H), SharedDetections())
    assert w._feet(100.0, 100.0, 0) == (100.0, 100.0)
    w = camera.CameraWorker({"feet_fix": True}, Mapper(CAM, POND), SharedDetections())
    assert w._feet(100.0, 100.0, 0) == (100.0, 100.0)


# ----------------------------------------------------------------------------- the check link
def test_check_link_hands_over_a_mapping_whole():
    link = camera.CheckLink()
    assert link.take_homography(0) is None
    link.send_homography([[1, 2, 3], [4, 5, 6], [7, 8, 9]])
    seq, H = link.take_homography(0)
    assert H == [[1, 2, 3], [4, 5, 6], [7, 8, 9]] and seq == 2
    assert link.take_homography(seq) is None
    link.hom[0] = 3                     # half written
    assert link.take_homography(seq) is None
    assert link.request() == 1 and link.request() == 2
    link.hold_exposure(True)
    assert link.lock.value == 1


# ----------------------------------------------------------------------------- a knocked camera
def _texture(seed=1, size=(960, 1280)):
    rng = np.random.default_rng(seed)
    small = rng.uniform(0, 255, (size[0] // 16, size[1] // 16))
    img = np.kron(small, np.ones((16, 16)))
    from numpy.lib.stride_tricks import sliding_window_view
    pad = np.pad(img, 3, mode="edge")
    return sliding_window_view(pad, (7, 7)).mean(axis=(2, 3))   # (soft edges, like a real room)


def _view(room_img, A):
    """What the camera sees after moving by A (3x3, reference pixels -> now pixels): sample the
    room picture (twice camera size, centred) at A^-1 of each camera pixel."""
    ys, xs = np.mgrid[0:CAM[1], 0:CAM[0]].astype(np.float64)
    Ai = np.linalg.inv(A)
    sx = Ai[0, 0] * xs + Ai[0, 1] * ys + Ai[0, 2] + CAM[0] / 2
    sy = Ai[1, 0] * xs + Ai[1, 1] * ys + Ai[1, 2] + CAM[1] / 2
    x0, y0 = np.floor(sx).astype(int), np.floor(sy).astype(int)
    fx, fy = sx - x0, sy - y0
    im = room_img
    v = (im[y0, x0] * (1 - fx) * (1 - fy) + im[y0, x0 + 1] * fx * (1 - fy) +
         im[y0 + 1, x0] * (1 - fx) * fy + im[y0 + 1, x0 + 1] * fx * fy)
    return v.astype(np.uint8)


def _small_projection():
    """A mapping where the picture covers the middle of the camera's view (room all round it)."""
    src = [(200, 150), (440, 150), (440, 330), (200, 330)]
    return geometry.find_homography(src, [(0, 0), (960, 0), (960, 540), (0, 540)])


def _move(dx, dy, deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    cx, cy = CAM[0] / 2, CAM[1] / 2
    T = np.array([[1, 0, cx], [0, 1, cy], [0, 0, 1.0]])
    R = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1.0]])
    M = np.array([[1, 0, dx], [0, 1, dy], [0, 0, 1.0]])
    return M @ T @ R @ np.linalg.inv(T)


def test_shift_watch_sees_the_camera_knocked_and_says_by_how_much():
    room = _texture()
    w = camera.ShiftWatch(_small_projection(), CAM, POND, every=0)
    assert w.usable
    assert w.update(_view(room, np.eye(3)), 0) is None              # (the reference)
    assert len(w.patches) >= 5
    for t in range(1, 4):
        assert w.update(_view(room, np.eye(3)), t) is None          # nothing moved
    A = _move(9.0, -6.0, 1.5)
    got = None
    for t in range(4, 8):
        got = w.update(_view(room, A), t) if got is None else got
    assert got is not None, "three looks in a row agree: a move"
    for x, y in ((100, 100), (540, 100), (320, 240), (100, 380), (540, 380)):
        gx, gy = apply(got, x, y)
        tx, ty = apply(A, x, y)
        assert math.hypot(gx - tx, gy - ty) < 2.0, (x, y, (gx, gy), (tx, ty))


def test_shift_watch_ignores_someone_walking_past():
    room = _texture(2)
    w = camera.ShiftWatch(_small_projection(), CAM, POND, every=0)
    w.update(_view(room, np.eye(3)), 0)
    for t in range(1, 6):
        img = _view(room, np.eye(3)).copy()
        x = 40 + 60 * t
        img[300:420, x:x + 80] = 30                                 # a person, moving along
        assert w.update(img, t) is None


def test_shift_watch_gives_up_when_the_picture_fills_the_view():
    w = camera.ShiftWatch(geometry.find_homography([(0, 0), (640, 0), (640, 480), (0, 480)],
                                                   [(0, 0), (960, 0), (960, 540), (0, 540)]), CAM, POND)
    assert not w.usable


def test_shift_watch_wont_be_fooled_by_floorboards():
    """Stripes repeat: a patch matches in many places, so it mustn't vote."""
    xs = np.arange(1280)
    boards = np.tile((128 + 100 * np.sin(xs / 7.0))[None, :], (960, 1))
    w = camera.ShiftWatch(_small_projection(), CAM, POND, every=0)
    w.update(_view(boards, np.eye(3)), 0)
    for t in range(1, 6):
        assert w.update(_view(boards, _move(14, 0, 0)), t) is None


# ----------------------------------------------------------------------------- the camera's part
def test_the_camera_follows_a_knock_and_serves_check_pictures(monkeypatch):
    from tests.test_camera_mock import FakePicamera2, FakeRequest, install_fakes
    install_fakes(monkeypatch)
    room = _texture(3)
    state = {"A": np.eye(3)}

    def frame():
        return _view(room, state["A"])
    monkeypatch.setattr(FakeRequest, "make_array", lambda self, stream: frame())
    monkeypatch.setattr(FakePicamera2, "capture_array", lambda self, stream="main": (time.sleep(0.005), frame())[1])
    controls = []
    monkeypatch.setattr(FakePicamera2, "set_controls", lambda self, c: controls.append(c))
    from koipond import config
    cfg = config.load("/nonexistent")
    shared = SharedDetections()
    H0 = _small_projection()
    w = camera.CameraWorker(dict(cfg["camera"], move_check_seconds=0.05), Mapper(CAM, POND, H0), shared)
    w.start()
    try:
        rid = w.check.request()
        deadline = time.monotonic() + 3
        while shared.take_check_frame(rid) is None:
            assert time.monotonic() < deadline, "check picture"
            time.sleep(0.02)
        w.check.hold_exposure(True)
        deadline = time.monotonic() + 3
        while not any(c.get("AeEnable") is False for c in controls):
            assert time.monotonic() < deadline, "exposure held"
            time.sleep(0.02)
        w.check.hold_exposure(False)
        time.sleep(0.6)                       # (the move watch has its reference by now)
        state["A"] = _move(10.0, 4.0, 0.0)
        deadline = time.monotonic() + 5
        while (moved := shared.take_camera_moved()) is None:
            assert time.monotonic() < deadline, "the knock was noticed"
            time.sleep(0.02)
        H1 = np.asarray(w.mapper.H)
        # a floor point now seen 10 px right of where it used to be maps to the same place
        old = apply(H0, 320, 240)
        new = apply(H1, 330, 244)
        assert math.hypot(old[0] - new[0], old[1] - new[1]) < 4.0
        assert abs(moved[1]["dx"] - 10) < 1.5
        w.check.send_homography(H0.tolist())   # the check's verdict wins
        deadline = time.monotonic() + 3
        while not np.allclose(w.mapper.H, H0):
            assert time.monotonic() < deadline
            time.sleep(0.02)
    finally:
        w.stop()
        w.join(2)



# ----------------------------------------------------------------------------- the dot check
class FakeCamera:
    """The check's camera: given what the projector shows, the camera picture through the TRUE
    mapping (which the stored one may not match)."""

    def __init__(self, true_H, align, sees=True, lag=0):
        self.Hinv = np.linalg.inv(np.asarray(true_H, dtype=np.float64))
        self.align, self.sees = align, sees
        self.frames = {}
        self.lock = types.SimpleNamespace(value=0)
        self.n = 0

    # CheckLink
    def request(self):
        self.n += 1
        self.frames[self.n] = self._picture()
        return self.n

    def hold_exposure(self, on):
        self.lock.value = int(on)

    def send_homography(self, H):
        self.sent = H

    # SharedDetections
    def take_check_frame(self, rid):
        return self.frames.pop(rid, None)

    def _picture(self):
        img = np.full((CAM[1], CAM[0]), 20, np.uint8)
        r = self.align.run
        if self.sees and r and r["phase"] == "dot":
            tx, ty = self.align.targets[r["i"]]
            cx, cy = apply(self.Hinv, tx, ty)
            ys, xs = np.ogrid[0:CAM[1], 0:CAM[0]]
            img[(xs - cx) ** 2 + (ys - cy) ** 2 <= 8 ** 2] = 220
        return img


def _drive(align, cam, people=lambda t: 0, limit=40.0, dt=1 / 30):
    t = 1000.0
    align.start(t)
    while align.active and t < 1000 + limit:
        t += dt
        res = align.step(t, people(t))
        if res:
            return res
    return None


def _check(mapper, cfg=None, tmp=None):
    a = AlignCheck(None, None, mapper, POND, cfg or {"tolerance": 0.015}, tmp)
    return a


def test_a_lined_up_camera_passes_the_check():
    room = Room()
    mapper = Mapper(CAM, POND, room.H)
    a = _check(mapper)
    cam = FakeCamera(room.H, a)
    a.link = a.shared = cam
    res = _drive(a, cam)
    assert res["ok"] and not res["moved"] and res["seen"] == 12 and res["error_px"] < 3
    assert cam.lock.value == 0, "exposure let go afterwards"


@pytest.mark.parametrize("what", ["camera", "projector"])
def test_a_moved_camera_or_projector_is_realigned(what, tmp_path):
    room = Room()
    old = room.H
    if what == "camera":
        true = old @ np.linalg.inv(_move(14.0, -9.0, 2.0))       # the camera turned on its mount
    else:
        shift = np.array([[1, 0, 30.0], [0, 1, 18.0], [0, 0, 1]])  # the picture slid on the floor
        true = shift @ old
        true = true / true[2, 2]
    cal = tmp_path / "calibration.json"
    mapper = Mapper(CAM, POND, old)
    mapper.save(cal, {"rgb_gain": [250, 240, 230]})
    a = _check(mapper, tmp=cal)
    cam = FakeCamera(true, a)
    a.link = a.shared = cam
    res = _drive(a, cam)
    assert res["ok"] and res["moved"] and res["error_px"] > 8
    a.apply(res["H"], "alignment check")
    for x, y in ((50, 50), (600, 60), (320, 240), (100, 420), (590, 430)):
        p, q = apply(mapper.H, x, y), apply(true, x, y)
        assert math.hypot(p[0] - q[0], p[1] - q[1]) < 3, (x, y)
    assert cam.sent == mapper.H, "handed to the camera"
    saved = Mapper.load(cal, CAM, POND)
    assert np.allclose(saved.H, mapper.H)
    import json
    kept = json.load(open(cal))
    assert kept["rgb_gain"] == [250, 240, 230] and kept["adjusted_why"] == "alignment check"


def test_someone_stepping_on_stops_the_check_at_once():
    room = Room()
    a = _check(Mapper(CAM, POND, room.H))
    cam = FakeCamera(room.H, a)
    a.link = a.shared = cam
    res = _drive(a, cam, people=lambda t: 1 if t > 1002 else 0)
    assert res["aborted"] and not a.active and cam.lock.value == 0
    assert a.failures == 0, "not a failure: just try again later"


def test_a_camera_that_cant_see_the_dots_counts_as_a_miss():
    room = Room()
    a = _check(Mapper(CAM, POND, room.H))
    cam = FakeCamera(room.H, a, sees=False)
    a.link = a.shared = cam
    res = _drive(a, cam)
    assert not res["ok"] and "saw only 0" in res["why"] and a.failures == 1
    assert a.next_due > 1000 + a.RETRY_S - 60


def test_no_picture_from_the_camera_stops_the_check():
    room = Room()
    a = _check(Mapper(CAM, POND, room.H))
    cam = FakeCamera(room.H, a)
    cam.take_check_frame = lambda rid: None
    a.link = a.shared = cam
    res = _drive(a, cam)
    assert res["aborted"] == "the camera sent no picture"


def test_when_the_check_runs():
    a = _check(Mapper(CAM, POND, Room().H), {"every_minutes": 30, "empty_seconds": 90}, None)
    t0 = a.next_due - a.FIRST_S
    assert not a.due(t0 + 30, 0, True)                       # too soon after start
    assert not a.due(a.next_due + 1, 1, True)                # someone there
    assert not a.due(a.next_due + 60, 0, True)               # (empty from here)
    assert not a.due(a.next_due + 100, 0, True)              # empty only 40 s
    assert a.due(a.next_due + 151, 0, True)
    assert not a.due(a.next_due + 200, 0, False)             # night, menu, fading
    a.check_soon()
    a.due(5000, 1, True)
    assert not a.due(5010, 0, True) and not a.due(5025, 0, True)
    assert a.due(5031, 0, True)                              # soon: 20 s of empty floor will do
    a.check_soon(5.0)                                        # koi-pond align: 5 s
    a.due(6000, 1, True)
    assert not a.due(6001, 0, True) and a.due(6006.5, 0, True)
    assert not _check(Mapper(CAM, POND), {}, None).due(1e9, 0, True), "nothing to check without a calibration"


def test_the_check_draws_black_and_one_dot():
    import pygame
    room = Room()
    a = _check(Mapper(CAM, POND, room.H))
    cam = FakeCamera(room.H, a)
    a.link = a.shared = cam
    surf = pygame.Surface(POND)
    surf.fill((40, 90, 120))
    a.start(0.0)
    a.draw(surf)
    assert surf.get_at((480, 270))[:3] == (0, 0, 0)
    a.run.update(phase="dot", i=0)
    a.draw(surf)
    tx, ty = a.targets[0]
    assert surf.get_at((int(tx), int(ty)))[:3] == (255, 255, 255)


def test_saving_a_mapping_keeps_the_rest_of_the_calibration(tmp_path):
    import json
    cal = tmp_path / "calibration.json"
    m = Mapper(CAM, POND, Room().H)
    m.save(cal, {"rgb_gain": [255, 250, 240], "contrast": 12.5})
    m.H = (np.asarray(m.H) @ np.diag([1.01, 1, 1])).tolist()
    save_mapping(m, cal, "camera moved")
    d = json.load(open(cal))
    assert d["rgb_gain"] == [255, 250, 240] and d["contrast"] == 12.5 and d["adjusted_why"] == "camera moved"
    assert np.allclose(d["homography"], m.H)
    assert list((tmp_path / "profiles").glob("before-*.json")), "the old one kept"


# ----------------------------------------------------------------------------- in the running pond
def test_the_pond_runs_the_check_and_saves_a_realignment(tmp_path, monkeypatch):
    """The whole loop: an empty floor -> the check runs (drawn over the scene) -> the projector had
    slid -> the new mapping is used, handed to the camera and saved; the camera noticing a knock
    is saved too and asks for a check soon."""
    import json

    import pygame

    from koipond import app
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    room = Room()
    cal = tmp_path / "calibration.json"
    Mapper(CAM, POND, room.H).save(cal, {"rgb_gain": [255, 255, 255]})
    true = np.array([[1, 0, 25.0], [0, 1, -15.0], [0, 0, 1]]) @ room.H     # the picture slid
    made = []
    real_init = AlignCheck.__init__

    def init(self, *a, **k):
        real_init(self, *a, **k)
        made.append(self)
    monkeypatch.setattr(AlignCheck, "__init__", init)
    monkeypatch.setattr(AlignCheck, "due", lambda self, now, people, can_show: can_show and self.last is None)
    shared_box = {}

    class FakeWorker:
        def __init__(self, cc, mapper, shared, *a, **k):
            self.mapper, self.shared = mapper, shared
            self.snapshot_request = types.SimpleNamespace(set=lambda *a: None, is_set=lambda: False)
            self.cam = None
            shared_box["shared"] = shared

        @property
        def check(self):
            if self.cam is None:
                me = self

                class Link(FakeCamera):
                    def request(inner):
                        rid = FakeCamera.request(inner)
                        me.shared.check_frame(rid, inner.frames.pop(rid))
                        return rid
                self.cam = Link(true, None)
            return self.cam

        def start(self):
            pass

        def stop(self):
            pass

        def join(self, timeout=None):
            pass
    monkeypatch.setattr(camera, "CameraWorker", FakeWorker)
    real_get = pygame.event.get
    n = [0]

    def get(*a, **k):
        n[0] += 1
        if made and not getattr(made[0], "_bound", False):
            made[0].link.align = made[0]
            made[0]._bound = True
        if n[0] == 3:            # the camera says it was knocked, too
            shared_box["shared"].camera_moved(made[0].mapper.H, {"dx": 3.0, "dy": 0.0, "deg": 0.0})
        out = list(real_get(*a, **k))
        if n[0] > 600 or (made and made[0].last and n[0] > 20):
            out.append(pygame.event.Event(pygame.QUIT))
        return out
    monkeypatch.setattr(pygame.event, "get", get)
    monkeypatch.setattr(app, "setup", lambda *a, **k: pytest.fail("setup ran"))
    conf = tmp_path / "config.toml"
    conf.write_text('[rest]\nnight = ""\n')            # (whatever the time of day the test runs at)
    args = types.SimpleNamespace(config=str(conf), windowed=True, no_camera=False, demo=False, debug=False,
                                 no_log=False, fps=60, frames=0, screenshot=None, scene="koi")
    assert app.run(args) == 0
    a = made[0]
    assert a.last and a.last.get("moved"), a.last
    d = json.load(open(cal))
    for x, y in ((100, 100), (320, 240), (540, 380)):
        p, q = apply(d["homography"], x, y), apply(true, x, y)
        assert math.hypot(p[0] - q[0], p[1] - q[1]) < 3
    assert d["adjusted_why"] == "alignment check" and d["rgb_gain"] == [255, 255, 255]
    assert a.link.sent == d["homography"]
    ev = [json.loads(line) for f in (tmp_path / "logs").glob("events-*.jsonl") for line in open(f)]
    checks = [e for e in ev if e["type"] == "align_check"]
    assert checks and checks[-1]["moved"] and "H" not in checks[-1]
    assert any(e["type"] == "camera_moved" and e["dx"] == 3.0 for e in ev)


def test_the_camera_process_passes_check_pictures_and_knocks_up():
    """In its own process the camera's news comes up the pipe: the app's copy of the mapping
    follows a knock (a restarted camera process starts from it), and check pictures arrive."""
    shared = SharedDetections()
    mapper = Mapper(CAM, POND, Room().H)
    cp = camera.CameraProcess.__new__(camera.CameraProcess)
    cp.shared, cp.mapper, cp.dlog = shared, mapper, None
    img = np.zeros((480, 640), np.uint8)
    cp._handle(("check", 7, img))
    assert shared.take_check_frame(7) is img and shared.take_check_frame(7) is None
    H = (np.asarray(mapper.H) @ np.diag([1.02, 1, 1])).tolist()
    cp._handle(("moved", H, {"dx": 4.0}))
    assert np.allclose(mapper.H, H)
    assert shared.take_camera_moved() == (H, {"dx": 4.0})
    link = camera._ToParent(types.SimpleNamespace(send=lambda m: sent.append(m)))
    sent = []
    link.check_frame(3, img)
    link.camera_moved(H, {"dx": 1})
    assert [m[0] for m in sent] == ["check", "moved"]
