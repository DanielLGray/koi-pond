"""The pond with the newer pieces switched on: the phone page, calm mode, keystone, glare, lidar."""
import json
import os
import sys
import types

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

from koipond import app, keystone, lidar, phone  # noqa: E402
from koipond.geometry import Mapper, apply  # noqa: E402

SCRIPT = [(10, ("scene", "trains")), (40, ("calm", "on")), (80, ("keystone", "start")), (90, ("keystone", "1")),
          (100, ("keystone", "right")), (101, ("keystone", "right")), (102, ("keystone", "down")),
          (110, ("keystone", "done")), (120, ("quiet", "on")), (130, ("align", ""))]


class FakePhone:
    made = []

    def __init__(self, state, port, scenes, titles):
        self.script = list(SCRIPT)
        self.status = {}
        self.frames = 0
        self.stopped = False
        FakePhone.made.append(self)

    def start(self):
        return self

    def stop(self):
        self.stopped = True

    def take(self):
        self.frames += 1
        out = []
        while self.script and self.script[0][0] <= self.frames:
            out.append(self.script.pop(0)[1])
        return out


class FakeLidar:
    def __init__(self, cfg, size, path=None):
        self.fit = types.SimpleNamespace(pairs=[], use_keystone=lambda ks: None,
                                         reshape=lambda M: setattr(self, "reshaped", M))
        self.reshaped = None

    def start(self):
        return self

    def stop(self):
        pass

    def feet(self, now=None):
        return [(100.0, 100.0), (130.0, 100.0)]

    def present(self, now=None):
        return True

    def status(self, now=None):
        return {"legs": [{"x_mm": 1, "y_mm": 2}], "mapped": "config"}

    def health(self, now=None):
        return {"legs": 2}


def run_args(conf, frames=200, scene=None):
    return types.SimpleNamespace(config=str(conf), windowed=False, no_camera=True, demo=True, debug=False,
                                 no_log=False, fps=30, frames=frames, screenshot=None, scene=scene)


def events(state):
    return [json.loads(line) for f in sorted((state / "logs").glob("events-*.jsonl")) for line in open(f)]


def test_phone_requests_calm_and_keystone(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    monkeypatch.setattr(phone, "PhoneServer", FakePhone)
    monkeypatch.setattr(lidar, "Lidar", FakeLidar)
    FakePhone.made.clear()
    H0 = np.array([[1.4, 0.05, 20.0], [0.02, 1.1, 10.0], [0.0, 0.0001, 1.0]])
    Mapper((640, 480), (480, 270), H0).save(tmp_path / "calibration.json", {"rgb_gain": [250, 250, 250]})
    conf = tmp_path / "c.toml"
    conf.write_text('[display]\nwidth = 480\nheight = 270\n[phone]\nenabled = true\n[lidar]\nenabled = true\n'
                    '[rest]\nnight = ""\n[weather]\nenabled = false\n')
    assert app.run(run_args(conf)) == 0
    p = FakePhone.made[0]
    assert p.stopped and p.status["scene"] in ("koi", "bubbles", "space", "fireflies", "followme", "paint")
    assert p.status["calm"] is True and p.status["quiet"] is True and p.status["keystone_editing"] is False
    ev = events(tmp_path)
    scenes = [e["name"] for e in ev if e["type"] == "scene"]
    assert "trains" in scenes and scenes[-1] != "trains", "calm mode left the trains for a gentle scene"
    assert [e["action"] for e in ev if e["type"] == "phone"][:3] == ["scene", "calm", "keystone"]
    assert (tmp_path / "calm").read_text().strip() == "on"
    # the keystone: corner 1 moved in, saved, and the camera's mapping moved with the picture
    ks = keystone.Keystone(tmp_path, (480, 270))
    assert ks.corners[0] == [2 * keystone.STEP, keystone.STEP]
    M = ks.matrix()
    H1 = np.asarray(Mapper.load(tmp_path / "calibration.json", (640, 480), (480, 270)).H)
    for c in ((50, 60), (320, 240), (600, 400)):
        old_screen = apply(H0, *c)                     # (square before: canvas = projector pixels)
        new_screen = apply(M, *apply(H1, *c))
        assert np.hypot(*np.subtract(old_screen, new_screen)) < 1e-6
    cal = json.loads((tmp_path / "calibration.json").read_text())
    assert cal["rgb_gain"] == [250, 250, 250] and cal["adjusted_why"] == "keystone"
    start = next(e for e in ev if e["type"] == "session_start")
    assert start["phone"] and start["lidar"] and start["glare"] and not start["keystone"]
    dev = json.loads((tmp_path / "devices.json").read_text())
    assert dev["lidar"]["mapped"] == "config"


def test_a_squared_up_picture_is_drawn_through_the_keystone(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    (tmp_path / keystone.FILE).write_text(json.dumps({"corners": [[0.05, 0.0], [0.95, 0.0], [1, 1], [0, 1]]}))
    conf = tmp_path / "c.toml"
    conf.write_text('[display]\nwidth = 480\nheight = 270\nflip_x = false\nflip_y = false\n'
                    '[rest]\nnight = ""\n[weather]\nenabled = false\n')
    seen = {}
    from koipond import display as display_mod
    orig_present = display_mod.Display.present

    def present(self):
        orig_present(self)
        seen["warp"] = self.warp is not None
        seen["corner"] = tuple(self.screen.get_at((1, 1)))[:3]
    monkeypatch.setattr(display_mod.Display, "present", present)
    assert app.run(run_args(conf, frames=20, scene="bubbles")) == 0
    assert seen["warp"] and seen["corner"] == (0, 0, 0), "outside the squared-up picture is black"
    start = next(e for e in events(tmp_path) if e["type"] == "session_start")
    assert start["keystone"] is True
