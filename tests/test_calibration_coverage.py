"""Calibration when the camera can't see all of the picture: light on a wall mustn't be taken for
dots and bend the mapping ("the camera's view folds over")."""
import json
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

from koipond import calibrate, geometry  # noqa: E402
from koipond.display import Display  # noqa: E402

sys.path.insert(0, os.path.dirname(__file__))
from test_core import FakeRig  # noqa: E402


class WallRig(FakeRig):
    """A camera that sees the left part of the picture only. When a dot is shown where it can't see,
    the dot's light lands on a wall at the edge of its view instead - a bright patch, like a dot."""

    def __init__(self, display, H, wall_x=632, upside_down=False):
        super().__init__(display, H)
        self.wall_x = wall_x
        self.upside_down = upside_down        # (the patch lands high when the dot is low)
        self.Hinv = np.linalg.inv(H)

    def gray(self):
        import pygame
        out = super().gray().astype(np.float32)
        arr = pygame.surfarray.array3d(self.display.canvas).mean(axis=2)          # (w, h)
        bright = np.argwhere(arr > 200)
        if len(bright) and len(bright) < 0.05 * arr.size:                         # one dot showing
            x, y = bright.mean(axis=0)
            cx, cy = geometry.apply(self.Hinv, x, y)
            if not (0 <= cx < 640 and 0 <= cy < 480):
                wy = int(np.clip(480 - cy if self.upside_down else cy, 20, 460))
                ys, xs = np.ogrid[0:480, 0:640]
                out[(xs - self.wall_x) ** 2 + (ys - wy) ** 2 <= 8 ** 2] = 230
        return out.clip(0, 255).astype(np.uint8)


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(calibrate.time, "sleep", lambda s: None)
    monkeypatch.setattr(calibrate, "_wait", lambda d, r, s: None)


def test_dots_on_the_wall_are_left_out(tmp_path, quick):
    display = Display((960, 540), headless=True)
    H = np.array([[1.25, 0.02, 0.0], [-0.01, 1.25, -60.0], [0, 0, 1.0]])   # sees x < ~800 of 960
    rig = WallRig(display, H)
    out = tmp_path / "calibration.json"
    rms, n = calibrate.run(display, rig, out)
    display.close()
    assert n == 9 and rms < 3.0
    m = geometry.Mapper.load(out, (640, 480), (960, 540))
    for x, y in [(100, 100), (320, 240), (500, 400)]:
        assert np.allclose(m.to_pond(x, y), geometry.apply(H, x, y), atol=4)
    dots = json.loads(out.read_text())["dots"]
    assert [k + 1 for k, d in enumerate(dots) if d["camera"] is None] == [4, 8, 12], \
        "light at the edge of the camera's view isn't a dot"
    assert (tmp_path / "calibration-view.png").stat().st_size > 1000


def test_wall_light_inside_the_view_is_left_out_too(tmp_path, quick):
    display = Display((960, 540), headless=True)
    H = np.array([[1.25, 0.02, 0.0], [-0.01, 1.25, -60.0], [0, 0, 1.0]])
    rig = WallRig(display, H, wall_x=590, upside_down=True)
    out = tmp_path / "calibration.json"
    rms, n = calibrate.run(display, rig, out)
    display.close()
    assert n == 12 and rms < 3.0
    saved = json.loads(out.read_text())
    dots = saved["dots"]
    assert [k + 1 for k, d in enumerate(dots) if d.get("used") is False] == [4, 8, 12]
    assert saved["dots_seen"] == 12 and saved["dots_used"] == 9
    m = geometry.Mapper.load(out, (640, 480), (960, 540))
    assert np.allclose(m.to_pond(320, 240), geometry.apply(H, 320, 240), atol=4)


def test_half_the_picture_out_of_view_says_where(tmp_path, quick, caplog):
    display = Display((960, 540), headless=True)
    H = np.array([[0.8, 0.0, 0.0], [0.0, 1.25, -60.0], [0, 0, 1.0]])        # sees x < 512 only
    rig = WallRig(display, H)
    rms, n = calibrate.run(display, rig, tmp_path / "calibration.json")
    display.close()
    assert n == 6
    assert "didn't see dots 3, 4, 7, 8, 11, 12, at the right (corners 2 and 3)" in caplog.text
    assert (tmp_path / "calibration-view.png").exists()


def test_dots_that_dont_agree_say_where(tmp_path, quick):
    display = Display((960, 540), headless=True)
    H = np.array([[0.8, 0.0, 0.0], [0.0, 1.25, -60.0], [0, 0, 1.0]])
    rig = WallRig(display, H, wall_x=560, upside_down=True)               # the light lands inside the view
    with pytest.raises(calibrate.CalibrationError) as e:
        calibrate.run(display, rig, tmp_path / "calibration.json")
    display.close()
    msg = str(e.value)
    assert "right (corners 2 and 3)" in msg and "calibration-view.png" in msg
    assert not (tmp_path / "calibration.json").exists(), "the previous calibration is kept"
    assert (tmp_path / "calibration-view.png").exists()


def test_a_dot_is_its_own_blob_not_the_middle_of_two():
    diff = np.zeros((480, 640), np.float32)
    ys, xs = np.ogrid[0:480, 0:640]
    diff[(xs - 100) ** 2 + (ys - 100) ** 2 <= 10 ** 2] = 200          # the dot
    diff[(xs - 520) ** 2 + (ys - 380) ** 2 <= 14 ** 2] = 140          # its light bouncing off a wall
    (x, y), peak = calibrate.find_dot(diff)
    assert abs(x - 100) < 3 and abs(y - 100) < 3


def test_the_largest_agreeing_set():
    H = np.array([[1.3, 0.05, 20.0], [0.0, 1.2, -40.0], [0.0, 0.0001, 1.0]])
    rng = np.random.default_rng(2)
    cam = rng.uniform([40, 40], [600, 440], (12, 2))
    pond = np.array([geometry.apply(H, *c) for c in cam])
    pond[[2, 7]] += [[120, -80], [-90, 150]]                          # two wrong ones
    ok = calibrate.consistent(cam, pond, (640, 480), (960, 540), 20.0)
    assert ok.tolist() == [i not in (2, 7) for i in range(12)]


def test_focus_ends_with_enter_and_waits_up_to_three_minutes(monkeypatch):
    import pygame
    display = Display((480, 270), headless=True)

    class Rig:
        def gray(self):
            return np.zeros((48, 64), np.uint8)
    clock = [0.0]
    monkeypatch.setattr(calibrate.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(calibrate, "_grab", lambda rig, n: (clock.__setitem__(0, clock[0] + 0.5),
                                                            np.zeros((48, 64), np.float32))[1])
    pressed = []

    def get():
        if clock[0] >= 20 and not pressed:
            pressed.append(clock[0])
            return [pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN)]
        return []
    monkeypatch.setattr(display.pg.event, "get", get)
    calibrate.focus(display, Rig(), lambda *a, **k: None)
    assert pressed and clock[0] < 25, "Enter ends it"
    assert calibrate.FOCUS_S >= 180
    display.close()


def test_the_picture_is_saved_even_when_almost_nothing_is_seen(tmp_path, quick):
    display = Display((960, 540), headless=True)
    H = np.array([[0.3, 0.0, 0.0], [0.0, 0.3, 0.0], [0, 0, 1.0]])         # sees only the top-left corner
    rig = WallRig(display, H)
    with pytest.raises(calibrate.CalibrationError, match="Only saw"):
        calibrate.run(display, rig, tmp_path / "calibration.json")
    display.close()
    assert (tmp_path / "calibration-view.png").exists()
