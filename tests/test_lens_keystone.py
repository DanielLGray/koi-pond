"""The camera lens's bend, and squaring up a trapezoid picture (keystone)."""
import json
import math
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame  # noqa: E402

from koipond import keystone as K  # noqa: E402
from koipond.geometry import Mapper, apply, fit_lens, undistort  # noqa: E402

CAM, POND = (640, 480), (960, 540)
TARGETS = [(960 * (0.12 + 0.76 * i / 3), 540 * (0.15 + 0.70 * j / 2)) for j in range(3) for i in range(4)]


def _bent_camera(k1, noise=0.4, seed=1):
    """Where a camera with lens bend k1 sees the twelve calibration dots."""
    H = np.array([[0.62, 0.05, 40.0], [-0.03, 0.66, 30.0], [0.00003, 0.00008, 1.0]])   # pond -> straight camera
    rng = np.random.default_rng(seed)
    cams = []
    for tx, ty in TARGETS:
        u = apply(H, tx, ty)
        x, y = u
        for _ in range(30):                  # bend it: the x whose straightening is u
            ux, uy = undistort(x, y, k1, CAM)
            x, y = x - (ux - u[0]), y - (uy - u[1])
        cams.append((x + rng.normal(0, noise), y + rng.normal(0, noise)))
    return cams


@pytest.mark.parametrize("k1", [0.06, 0.12, -0.08])
def test_a_bent_lens_is_found_and_straightened(k1):
    cams = _bent_camera(k1)
    got, H, rms = fit_lens(cams, TARGETS, CAM)
    assert abs(got - k1) < 0.02 and rms < 1.0
    m = Mapper(CAM, POND, H, got)
    for c, t in zip(cams, TARGETS):
        assert math.hypot(*np.subtract(m.to_pond(*c), t)) < 2.0


def test_a_straight_lens_is_left_alone():
    got, H, rms = fit_lens(_bent_camera(0.0), TARGETS, CAM)
    assert got == 0.0


def test_the_bend_is_saved_and_loaded(tmp_path):
    cams = _bent_camera(0.1)
    k1, H, _ = fit_lens(cams, TARGETS, CAM)
    Mapper(CAM, POND, H, k1).save(tmp_path / "cal.json")
    m = Mapper.load(tmp_path / "cal.json", CAM, POND)
    assert m.k1 == pytest.approx(k1, abs=1e-4)
    assert Mapper.load(tmp_path / "cal.json", (1280, 960), POND).k1 == 0.0, "another picture size: not carried over"
    data = json.loads((tmp_path / "cal.json").read_text())
    data["lens_k1"] = 7.0
    (tmp_path / "cal.json").write_text(json.dumps(data))
    assert Mapper.load(tmp_path / "cal.json", CAM, POND).k1 == 0.0, "nonsense is ignored"


def test_old_calibrations_have_no_bend(tmp_path):
    m = Mapper(CAM, POND, np.eye(3))
    m.save(tmp_path / "c.json")
    data = json.loads((tmp_path / "c.json").read_text())
    del data["lens_k1"]
    (tmp_path / "c.json").write_text(json.dumps(data))
    assert Mapper.load(tmp_path / "c.json", CAM, POND).k1 == 0.0


# ----------------------------------------------------------------------------- keystone
def test_corners_move_within_limits():
    ks = K.Keystone(None, POND)
    assert ks.square
    assert ks.nudge(0, 3, 0) and ks.corners[0] == [3 * K.STEP, 0.0]
    assert not ks.nudge(0, -10, 0), "not outside the projector's frame"
    for _ in range(200):
        ks.nudge(1, -1, 1)
    assert 1 - ks.corners[1][0] <= K.MOST + 1e-6, "not too far in"
    ks.reset()
    assert ks.square
    assert not K.valid([[0, 0], [1, 0], [0, 1], [1, 1]]), "corners in the wrong order"


def test_the_matrix_puts_the_canvas_corners_on_the_chosen_spots():
    corners = [[0.05, 0.0], [0.95, 0.02], [1.0, 1.0], [0.0, 0.97]]
    M = K.matrix(corners, POND)
    W, H = POND
    for (cx, cy), (fx, fy) in zip(((0, 0), (W, 0), (W, H), (0, H)), corners):
        x, y = apply(M, cx, cy)
        assert abs(x - fx * W) < 1e-6 and abs(y - fy * H) < 1e-6


def test_saved_and_loaded(tmp_path):
    ks = K.Keystone(tmp_path, POND)
    ks.nudge(2, -5, -2)
    ks.save()
    assert K.Keystone(tmp_path, POND).corners == ks.corners
    (tmp_path / K.FILE).write_text('{"corners": [[0, 0]]}')
    assert K.Keystone(tmp_path, POND).square, "a broken file is ignored"


@pytest.mark.parametrize("use_cv2", [True, False])
@pytest.mark.parametrize("flip", [(False, False), (True, True)])
def test_the_warp_draws_through_the_keystone(use_cv2, flip, monkeypatch):
    pygame.display.init()
    W, H = 320, 180
    screen = pygame.Surface((W, H), 0, 32)
    canvas = pygame.Surface((W, H), 0, 32)
    canvas.fill((200, 100, 50))
    pygame.draw.rect(canvas, (10, 250, 10), (150, 80, 20, 20))
    if use_cv2:
        pytest.importorskip("cv2")
    else:
        monkeypatch.setitem(sys.modules, "cv2", None)       # (as on a Pi without python3-opencv)
    corners = [[0.1, 0.0], [0.9, 0.0], [1.0, 1.0], [0.0, 1.0]]
    M = K.matrix(corners, (W, H))
    w = K.Warp(M, (W, H), flip)
    assert (w.cv2 is not None) == use_cv2
    assert w.apply(canvas, screen, pygame)

    def at(x, y):                       # where canvas (x, y) ends up on the screen
        sx, sy = apply(M, x, y)
        if flip[0]:
            sx = W - 1 - sx
        if flip[1]:
            sy = H - 1 - sy
        return int(round(sx)), int(round(sy))
    assert screen.get_at(at(160, 90))[:3] == (10, 250, 10)
    assert screen.get_at(at(40, 40))[:3] == (200, 100, 50)
    top_corner = (2, 2) if not flip[0] else (W - 3, H - 3)
    assert screen.get_at(top_corner)[:3] == (0, 0, 0), "outside the squared-up picture: black"


def test_the_display_maps_the_mouse_back_through_the_keystone():
    from koipond.display import Display
    d = Display((320, 180), headless=True, flip_x=True, flip_y=True)
    M = K.matrix([[0.1, 0.0], [0.9, 0.0], [1.0, 1.0], [0.0, 1.0]], (320, 180))
    d.set_keystone(M)
    assert d.canvas is not d.screen and d.warp is not None
    sx, sy = apply(M, 100, 60)
    x, y = d.to_canvas((320 - sx, 180 - sy))
    assert abs(x - 100) < 1e-6 and abs(y - 60) < 1e-6
    d.canvas.fill((255, 255, 255))
    d.present()
    d.set_keystone(None)
    assert d.warp is None
    d.close()
