"""Every scene runs, draws and reacts to people the way the README says."""
import json
import math
import os
import random
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SDL_VIDEODRIVER"] = "dummy"

import pygame  # noqa: E402
import pytest  # noqa: E402

from koipond import app, config  # noqa: E402
from koipond.app import DemoVisitors  # noqa: E402
from koipond.scenes import SCENES, make_scene  # noqa: E402
from koipond.scenes.bowling import Game  # noqa: E402
from koipond.tracker import PeopleTracker  # noqa: E402

DT = 1 / 30
SIZE = (960, 540)


@pytest.fixture(scope="module", autouse=True)
def _pygame():
    pygame.display.init()
    yield


def cfg(**over):
    c = config.load("/nonexistent")
    for key, val in over.items():
        sec, k = key.split("__")
        c[sec][k] = val
    return c


def run(scene, seconds, points=lambda t: [], t0=0.0):
    tr = getattr(scene, "_tr", None) or PeopleTracker()
    scene._tr = tr
    now = t0
    for _ in range(int(seconds / DT)):
        now += DT
        scene.update(DT, tr.update(points(now), now), now)
    return now


@pytest.mark.parametrize("name", SCENES)
def test_scene_runs_draws_and_reports(name):
    sc = make_scene(name, SIZE, cfg(), seed=1)
    surf = pygame.Surface(SIZE)
    demo = DemoVisitors(*SIZE, random.Random(2))
    tr = PeopleTracker()
    now = 0.0
    for i in range(600):
        now += DT
        sc.update(DT, tr.update(demo.points(now, DT), now), now)
        if i % 50 == 0:
            sc.draw(surf)
            sc.poke(480, 300)
    sc.draw(surf)
    json.dumps({"g": sc.gauges(), "s": sc.state(), "c": sc.counters})  # loggable
    assert sc.name == name and isinstance(sc.self_motion_near(480, 270), bool)


def test_koi_flock_to_someone_standing_still():
    sc = make_scene("koi", SIZE, cfg(), seed=4)
    spot = (250, 380)
    run(sc, 3)  # nobody yet
    run(sc, 3 + 2.5 + 6 + 3, lambda t: [(spot[0], spot[1], 40)], t0=3)
    near = sum(1 for f in sc.fish if math.hypot(f.x - spot[0], f.y - spot[1]) < 230)
    assert near >= len(sc.fish) - 1, f"only {near} of {len(sc.fish)} koi came"
    assert sum(f.feeding for f in sc.fish) >= len(sc.fish) // 2


def test_koi_flock_waits_for_calm_seconds():
    sc = make_scene("koi", SIZE, cfg(behaviour__calm_seconds=30.0), seed=4)
    run(sc, 8, lambda t: [(250, 380, 40)])
    assert not any(f.feeding for f in sc.fish)


def test_bubbles_pop_when_walked_through():
    sc = make_scene("bubbles", SIZE, cfg(), seed=3)
    run(sc, 2)
    run(sc, 5, lambda t: [(60 + (t - 2) * 180, 270, 45)], t0=2)
    assert sc.popped >= 2
    assert len(sc.bubbles) > 5, "new bubbles keep coming"


def test_race_cars_queue_behind_people_and_restart():
    sc = make_scene("race", SIZE, cfg(), seed=3)
    now = run(sc, 15)
    s0 = 0.55 * sc.path.length
    a = sc.path.offset(s0, sc.hw * 0.45)
    b = sc.path.offset(s0, -sc.hw * 0.45)
    now = run(sc, 20, lambda t: [(a[0], a[1], 40), (b[0], b[1], 40)], t0=now)
    assert all(c.v < 1 for c in sc.cars), [round(c.v) for c in sc.cars]
    for c in sc.cars:  # nobody drove through the people
        assert not (0 < sc.path.ahead(s0, c.s) < 25)
    run(sc, 6, t0=now)
    assert sum(1 for c in sc.cars if c.v > 50) >= 4


def test_race_cars_steer_round_someone_on_one_side():
    sc = make_scene("race", SIZE, cfg(), seed=3)
    now = run(sc, 15)
    a = sc.path.offset(0.55 * sc.path.length, sc.hw * 0.45)
    laps0 = sc.counters["laps"]
    run(sc, 30, lambda t: [(a[0], a[1], 40)], t0=now)
    assert sc.counters["dodges"] >= 1 and sc.counters["laps"] > laps0 + 6


def test_trains_stop_for_people_and_share_the_diamond():
    sc = make_scene("trains", SIZE, cfg(trains__frequency=2.0), seed=2)
    A = sc.lines[0]
    x, y, _ = A.at(sc.diamond[0] + 160)
    now = 0.0
    tr = PeopleTracker()
    for _ in range(int(60 / DT)):
        now += DT
        sc.update(DT, tr.update([(x, y, 40)] if now < 40 else [], now), now)
        inside = 0
        for t in sc.trains:
            lo, hi = t.span()
            sd = sc.diamond[t.line]
            if lo < sd + sc.block * 0.5 and hi > sd - sc.block * 0.5:
                inside += 1
        assert inside <= 1, "two trains on the diamond at once"
        for t in sc.trains:
            if t.line == 0 and now < 40:
                # the front never reaches the person
                s_p = A.nearest(x, y)[0]
                assert (s_p - t.s) * t.dir > 0 or (t.s - s_p) * t.dir > t.length - 1 or abs(s_p - t.s) > 30
    assert sc.counters["horns"] >= 1 and sc.counters["trains"] >= 3


def test_bowling_scoring():
    def play(rolls):
        g = Game()
        for r in rolls:
            g.add(r)
        return g
    assert play([10] * 12).totals()[-1] == 300
    assert play([9, 0] * 10).totals()[-1] == 90
    assert play([5, 5] * 10 + [5]).totals()[-1] == 150
    assert play([10, 7, 3, 9, 0, 10, 0, 8, 8, 2, 0, 6, 10, 10, 10, 8, 1]).totals()[-1] == 167
    g = play([0] * 18 + [7, 3, 10])
    assert g.over and g.marks(9) == ["7", "/", "X"] and g.totals()[-1] == 20
    assert play([3, 4]).totals() == [7]


def test_bowling_walk_up_roll_knocks_pins():
    sc = make_scene("bowling", SIZE, cfg(), seed=7)
    pts = {"x": 60.0}

    def walker(t):
        if t < 1.2:
            return [(pts["x"], sc.yc, 40)]
        if pts["x"] < sc.xf + 40:
            pts["x"] += 160 * DT
            return [(pts["x"], sc.yc, 40)]
        return []
    run(sc, 10, walker)
    assert sc.counters["rolls"] == 1 and sc.game.frames[0] and sc.game.frames[0][0] >= 1


def test_bowling_demo_and_spots_mode():
    sc = make_scene("bowling", SIZE, cfg(), seed=3)
    run(sc, 60)
    assert sc.demo and sc.counters["rolls"] >= 3
    sp = make_scene("bowling", SIZE, cfg(bowling__mode="spots"), seed=3)
    run(sp, 5, lambda t: [(sp.xh, sp.yc, 40)])
    assert sp.counters["rolls"] == 0  # nothing to knock over: real pins only


def test_scene_switching_in_the_app(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    app.write_scene_file(tmp_path, "trains")
    a = types.SimpleNamespace(config="/nonexistent", windowed=False, no_camera=True, demo=True, debug=True,
                              no_log=False, fps=None, frames=60, screenshot=None, scene=None)
    assert app.run(a) == 0
    ev = [json.loads(line) for f in (tmp_path / "logs").glob("events-*.jsonl") for line in open(f)]
    assert [e["name"] for e in ev if e["type"] == "scene"] == ["trains"]
    assert next(e for e in ev if e["type"] == "session_start")["scene"] == "trains"


def test_scene_manager_playlist(monkeypatch):
    from koipond import datalog

    c = cfg(scene__playlist=["bubbles", "bowling"], scene__rotate_minutes=0.01)
    dl = datalog.DataLog(c["datalog"], "/tmp/unused", enabled=False)
    m = app.SceneManager(SIZE, c, 1, dl, "bubbles")
    for _ in range(int(1.0 / DT)):
        m.tick(DT)
    assert m.scene.name == "bowling"
    assert not m.next("test")
    m.rotate_s = 0
    monkeypatch.setattr(app.time, "monotonic", lambda: m.unlock + .1)
    assert m.next("test") and m.scene.name == "bubbles"
    assert not m.switch("nope", "test")


def test_scene_transition_fades_for_five_seconds(monkeypatch):
    from koipond import datalog
    c = cfg()
    dl = datalog.DataLog(c["datalog"], "/tmp/unused", enabled=False)
    m = app.SceneManager(SIZE, c, 1, dl, "koi")
    monkeypatch.setattr(app.time, "monotonic", lambda: 100.0)
    assert m.next("test")
    assert m.FADE == 5.0 and m.fade == 5.0
