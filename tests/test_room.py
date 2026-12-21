import json
import sys

import numpy as np
import pytest

from koipond import profiles
from koipond.geometry import Mapper
from koipond.sound import Sound


def test_room_rollback(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    active = tmp_path / "calibration.json"
    size = (640, 480)
    Mapper(size, size, np.eye(3)).save(active)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["profile", *args])
        profiles.main()

    run("save", "morning")
    old = profiles.read(active)
    run("shift", "12", "-5")
    assert profiles.drift(old, profiles.read(active)) == pytest.approx(13)
    assert Mapper.load(active, size, size).to_pond(20, 20) == (32, 15)
    assert list((tmp_path / "profiles").glob("before-*.json"))
    run("restore", "morning")
    assert profiles.drift(old, profiles.read(active)) == 0
    with pytest.raises(SystemExit):
        run("shift", "500", "0")
    assert json.loads(active.read_text())["homography"] == old["homography"]


def test_audio_level_only():
    s = Sound({"enabled": False, "microphone": False})
    s.measure(np.ones(100), 100, None, None)
    assert s.update("koi") == 1 and s.clips == 1
    s.last -= 1
    assert s.update("space") == 0


def test_neutral_gain():
    from koipond.calibrate import neutral_gain
    black = np.zeros((10, 10, 3))
    assert neutral_gain(black, black) == [255]*3
    assert neutral_gain(black + [120, 100, 80], black) == [191, 204, 255]


def test_sensors_ignore_stale_and_map_hands(monkeypatch):
    from types import SimpleNamespace
    from koipond import sensors
    from unittest.mock import Mock
    sock = Mock()
    monkeypatch.setattr(sensors.socket, "socket", lambda *args: sock)
    now = sensors.time.time()
    sock.recv.side_effect = [json.dumps(dict(kind="hand", time=now, points=[[.5, .25]])).encode(),
                             json.dumps(dict(kind="touch", time=now-10, points=[[0, 0]])).encode(),
                             BlockingIOError()]
    scene = SimpleNamespace(w=960, h=540)
    reader = sensors.Sensors()
    reader.poll(scene)
    reader.presented()
    assert scene.hands == [(480, 135)]
    assert "present_ms" in reader.health()["hand"] and "touch" not in reader.health()
