"""Floor surfaces: presets, high-visibility drawing, test pattern, contrast measurement."""
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SDL_VIDEODRIVER"] = "dummy"

import pygame  # noqa: E402
import pytest  # noqa: E402

from koipond import calibrate, config, geometry  # noqa: E402
from koipond.scenes import EXTRA, SCENES, make_scene  # noqa: E402
from koipond.tracker import PeopleTracker  # noqa: E402

SIZE = (1280, 720)


@pytest.fixture(scope="module", autouse=True)
def _pygame():
    pygame.display.init()
    yield


def cfg_for(surface, tmp_path):
    p = tmp_path / f"{surface}.toml"
    p.write_text(f'[floor]\nsurface = "{surface}"\n')
    return config.load(str(p))


def test_carpet_is_the_default_and_presets_apply(tmp_path):
    c = config.load("/nonexistent")
    assert c["floor"]["surface"] == "carpet"
    assert c["display"]["outline"] and c["display"]["backdrop"] == "minimal" and c["bowling"]["lane"] == "lines"
    assert c["display"]["edge_fade"] == 0.09 and c["display"]["font_bold"]
    h = cfg_for("hardwood", tmp_path)
    assert h["display"]["outline"] and h["display"]["edge_fade"] == 0.0 and not h["display"]["font_bold"]
    w = cfg_for("white", tmp_path)
    assert not w["display"]["outline"] and w["display"]["backdrop"] == "full" and w["bowling"]["lane"] == "wood"
    assert w["pond"]["background_brightness"] == 0.55
    # a single setting in the file still wins over the preset
    p = tmp_path / "mix.toml"
    p.write_text('[floor]\nsurface = "hardwood"\n[display]\noutline = false\n')
    assert config.load(str(p))["display"]["outline"] is False


@pytest.mark.parametrize("surface", ["hardwood", "light", "white"])
@pytest.mark.parametrize("name", SCENES + EXTRA)
def test_every_scene_draws_on_every_surface(name, surface, tmp_path):
    sc = make_scene(name, SIZE, cfg_for(surface, tmp_path), seed=2)
    tr = PeopleTracker()
    surf = pygame.Surface(SIZE)
    now = 0.0
    for i in range(90):
        now += 1 / 30
        sc.update(1 / 30, tr.update([(300 + i * 5, 400, 50)], now), now)
    sc.draw(surf)


def test_hardwood_backdrops_leave_the_floor_dark(tmp_path):
    """Away from the action, a dark-floor scene should project (almost) nothing."""
    for name in ("koi", "bubbles", "race", "trains", "bowling"):
        sc = make_scene(name, SIZE, cfg_for("hardwood", tmp_path), seed=2)
        arr = pygame.surfarray.array3d(sc.bg).astype(np.float32)
        dark_share = (arr.max(axis=2) < 30).mean()
        assert dark_share > 0.5, f"{name}: only {dark_share:.0%} of the backdrop is dark"
        white = make_scene(name, SIZE, cfg_for("white", tmp_path), seed=2)
        if name in ("race", "trains", "bowling"):
            assert (pygame.surfarray.array3d(white.bg).max(axis=2) < 30).mean() < dark_share


def test_koi_get_a_light_rim_on_hardwood(tmp_path):
    sc = make_scene("koi", SIZE, cfg_for("hardwood", tmp_path), seed=2)
    assert all(f.rim > 0 for f in sc.fish)
    f = sc.fish[0]
    f.prepare()
    assert f._outer is not None and len(f._outer) == len(f._geom[5])
    plain = make_scene("koi", SIZE, cfg_for("white", tmp_path), seed=2)
    assert all(f.rim == 0 for f in plain.fish)


def test_test_pattern_follows_people():
    sc = make_scene("test", SIZE, config.load("/nonexistent"))
    tr = PeopleTracker()
    sc.update(0.1, tr.update([(640, 360, 50)], 0.1), 0.1)
    assert sc.state()["people"] == [[640, 360, ""]]


class FloorRig:
    """A pretend camera over a hardwood floor in a dim room: dim, warm, with ambient light."""

    size = (640, 480)

    def __init__(self, display, albedo=0.3, ambient=0.06):
        self.display, self.albedo, self.ambient = display, albedo, ambient
        H = np.array([[1.7, 0, -60], [0, 1.7, -110], [0, 0, 1]])
        ys, xs = np.mgrid[0:480, 0:640]
        self.px = (H[0, 0] * xs + H[0, 2]).astype(int)
        self.py = (H[1, 1] * ys + H[1, 2]).astype(int)
        self.H = H
        self.rng = np.random.default_rng(1)

    def gray(self):
        arr = pygame.surfarray.array3d(self.display.canvas).mean(axis=2).T
        h, w = arr.shape
        ok = (self.px >= 0) & (self.px < w) & (self.py >= 0) & (self.py < h)
        proj = np.zeros((480, 640))
        proj[ok] = (arr[self.py[ok], self.px[ok]] / 255.0) ** 2.2
        seen = self.albedo * (proj + self.ambient)
        noise = self.rng.normal(0, 0.004, seen.shape)
        return np.clip(((seen + noise).clip(0) ** (1 / 2.2)) * 255, 0, 255).astype(np.uint8)

    def lock_exposure(self):
        pass

    def unlock_exposure(self):
        pass


def test_calibration_on_a_dark_floor_measures_contrast(tmp_path, monkeypatch):
    from koipond.display import Display

    monkeypatch.setattr(calibrate.time, "sleep", lambda s: None)
    monkeypatch.setattr(calibrate, "_wait", lambda d, r, s: None)
    display = Display((960, 540), headless=True)
    out = tmp_path / "cal.json"
    rig = FloorRig(display, albedo=0.3, ambient=0.06)
    rms, n = calibrate.run(display, rig, out)
    dim_room = calibrate.run.contrast
    assert n >= 10 and rms < 4
    assert 8 < dim_room < 30, dim_room  # 1 / 0.06 ~ 17:1 in theory
    rig_lit = FloorRig(display, albedo=0.3, ambient=0.3)
    calibrate.run(display, rig_lit, tmp_path / "cal2.json")
    lit_room = calibrate.run.contrast
    display.close()
    assert lit_room < 6 < dim_room
    assert "LOW" in calibrate.contrast_verdict(lit_room)
    m = geometry.Mapper.load(out, (640, 480), (960, 540))
    assert np.allclose(m.to_pond(320, 240), geometry.apply(rig.H, 320, 240), atol=4)


def test_stats_flags_low_contrast(tmp_path):
    import json
    import time

    from koipond import stats

    day = time.strftime("%Y-%m-%d")
    with open(tmp_path / f"events-{day}.jsonl", "w") as f:
        f.write(json.dumps({"v": 1, "sid": "s", "ts": time.time(), "type": "session_start", "config": {},
                            "calibration": {"rms_error_px": 2.0, "contrast": 3.5}}) + "\n")
    tips = " ".join(stats.summarise(tmp_path, 1)["suggestions"])
    assert "contrast" in tips.lower()


def test_rim_scales_with_resolution(tmp_path):
    a = make_scene("koi", (960, 540), cfg_for("hardwood", tmp_path), seed=1)
    b = make_scene("koi", (1920, 1080), cfg_for("hardwood", tmp_path), seed=1)
    assert math.isclose(b.fish[0].rim / a.fish[0].rim, 2.0, rel_tol=0.05)
