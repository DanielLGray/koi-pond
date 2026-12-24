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


def test_space_one_star_per_arrival():
    from koipond.config import load
    from koipond.scenes.space import Space
    from koipond.tracker import Person
    space = Space((960, 540), load("/nonexistent"), seed=5)
    space.wait = 10
    visitor = Person(1, 100, 100, 32, 0)
    for i in range(30):
        space.update(1/30, [visitor], i/30)
    assert space.counters["shooting_stars"] == 1
    assert visitor.is_new  # Space must not consume the pond's splash flag.
    space.update(.03, [], 1.1)
    space.update(.03, [visitor], 1.2)
    assert space.counters["shooting_stars"] == 2


def test_empty_heartbeat_does_not_replace_touch_latency(monkeypatch):
    from unittest.mock import Mock
    from koipond import sensors
    sock = Mock()
    monkeypatch.setattr(sensors.socket, "socket", lambda *args: sock)
    monkeypatch.setattr(sensors.time, "time", lambda: 10.)
    touch = dict(kind="touch", time=9.85, points=[[.5, .5]])
    empty = dict(kind="touch", time=9.99, points=[])
    sock.recv.side_effect = [json.dumps(x).encode() for x in (touch, empty)] + [BlockingIOError()]
    reader = sensors.Sensors()
    scene = Mock(w=960, h=540)
    reader.poll(scene)
    reader.presented()
    scene.poke.assert_called_once_with(480, 270)
    assert reader.health()["touch"]["present_ms"] == 150
    assert "present_ms" not in reader.health()["touch"]


def test_old_calibrations_dont_pile_up(tmp_path, monkeypatch):
    from koipond import geometry
    monkeypatch.setattr(geometry, "BACKUPS", 5)
    path = tmp_path / "calibration.json"
    m = geometry.Mapper((640, 480), (960, 540), [[1.5, 0, 0], [0, 1.1, 0], [0, 0, 1]])
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "before-kitchen.json").write_text("{}")     # a room saved by hand
    for _ in range(12):
        m.save(path)
    ours = [p for p in (tmp_path / "profiles").glob("before-*.json") if p.stem[7:].isdigit()]
    assert len(ours) == 5
    assert (tmp_path / "profiles" / "before-kitchen.json").exists()


def test_undo_uses_the_automatic_backup_not_a_room_saved_by_hand(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    active = tmp_path / "calibration.json"
    size = (640, 480)
    Mapper(size, size, np.eye(3)).save(active)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["profile", *args])
        profiles.main()

    run("save", "before-party")                  # a room saved by hand, named like a backup
    run("shift", "12", "-5")
    run("shift", "4", "0")
    run("undo")                                  # back to the first shift, not to the party
    assert Mapper.load(active, size, size).to_pond(20, 20) == (32, 15)
