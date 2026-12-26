"""`koi-pond walk` (koipond/walk.py): a grown-up walks to nine stars; the cameras learn from it and
the report says what to change."""
import json
import math
import os
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

from koipond import walk as wk  # noqa: E402
from koipond.noirmap import NoirMaps  # noqa: E402
from koipond.tracker import Person  # noqa: E402
from test_noirmap import cam_frame  # noqa: E402

SIZE = (960, 540)
CAM = (480.0, 600.0)


def sight(x, y, line=900.0):          # (a NoIR whose touch line is far out: it sees every star)
    dx, dy = x - CAM[0], y - CAM[1]
    n = math.hypot(dx, dy)
    ux, uy = dx / n, dy / n
    return (CAM[0] + ux * line, CAM[1] + uy * line), (CAM[0] + ux * (line - 40), CAM[1] + uy * (line - 40))


def follow(w, *, ai_sees=lambda where: True, noir_sees=lambda where: True, ai_off=(10.0, 0.0),
           maps=None, give_up_after=None, seconds=400.0):
    """A grown-up walking to each star at 1.5 m/s-ish, standing on it until it turns green."""
    now, dt = 0.0, 1 / 30
    x, y = SIZE[0] / 2, SIZE[1] / 2
    while w.active and now < seconds:
        now += dt
        target = w.target
        if give_up_after is not None and now > give_up_after:
            people, rays = [], []
        else:
            if target is not None:
                tx, ty = target
                d = math.hypot(tx - x, ty - y)
                step = min(d, 300 * dt)
                if d > 0:
                    x, y = x + (tx - x) / d * step, y + (ty - y) / d * step
            where = w.stars[w.i][1] if 0 <= w.i < len(w.stars) else "start"
            p = Person(1, x + ai_off[0], y + ai_off[1], 20.0, now)
            people = [p] if ai_sees(where) else []
            rays = [sight(x, y)] if noir_sees(where) else []
            if maps is not None and rays:
                maps.raw("noir", now, cam_frame([(x, y)]))
        w.step(now, dt, people, rays, now, 54.0, 21.6)
    return now


def test_a_walk_where_both_cameras_see_everything():
    said = []
    w = wk.Walk(SIZE, 0.0, say=said.append)
    follow(w)
    rep = w.report()
    assert rep["result"] == "finished" and len(rep["stars"]) == 9
    assert all(s["reached"] and s["ai_seen"] for s in rep["stars"])
    assert rep["ai_off_median"] == pytest.approx(10 / 540, abs=0.005)
    assert rep["advice"] == ["Both cameras saw you everywhere: nothing to change."]
    assert said[0].startswith("Let's set up the cameras") and "Next star." in said and said[-1].startswith("Last one")


def test_it_says_where_the_ai_camera_cant_see_and_which_way_to_turn_the_noir():
    maps = NoirMaps(SIZE)
    w = wk.Walk(SIZE, 0.0, noir_maps=maps)
    follow(w, ai_sees=lambda where: where not in ("top left", "left side"),
           noir_sees=lambda where: "left" in where, maps=maps)
    rep = w.report()
    assert all(s["reached"] for s in rep["stars"])         # (the NoIR's word where the AI Camera can't see)
    text = " ".join(rep["advice"])
    assert "didn't see you at the top left and left side" in text
    assert "turn it a little towards the right" in text


def test_a_camera_that_puts_people_off_is_told_to_recalibrate():
    w = wk.Walk(SIZE, 0.0)
    follow(w, ai_off=(60.0, 0.0))
    assert any("recalibrate it" in a for a in w.report()["advice"])


def test_stars_no_one_reaches_are_given_up_and_an_empty_floor_stops_the_walk(monkeypatch):
    monkeypatch.setattr(wk.Walk, "TIMEOUT", 5.0)
    w = wk.Walk(SIZE, 0.0)
    follow(w, ai_sees=lambda where: where != "middle", noir_sees=lambda where: False)
    rep = w.report()
    assert rep["result"] == "finished" and not rep["stars"][-1]["reached"]
    assert any("No one was seen at the middle star" in a for a in rep["advice"])
    monkeypatch.setattr(wk.Walk, "GIVE_UP", 10.0)
    gone = wk.Walk(SIZE, 0.0)
    follow(gone, give_up_after=8.0)
    assert gone.report()["result"] == "nobody came"
    assert gone.report()["advice"][0].startswith("Nobody came to the stars")


def test_the_walk_makes_the_noirs_map():
    maps = NoirMaps(SIZE)
    w = wk.Walk(SIZE, 0.0, noir_maps=maps)
    follow(w, maps=maps)
    assert sum(s["noir_pairs"] for s in w.report()["stars"]) >= 20
    assert maps.finish_walk() == {"noir": "mapped"}
    assert maps.fit("noir").how == "walk"


def test_drawing_and_the_printed_report():
    import pygame
    pygame.init()
    canvas = pygame.Surface(SIZE)
    w = wk.Walk(SIZE, 0.0)
    w.draw(canvas, 0.0)                                    # (the intro's words)
    follow(w, seconds=20.0)
    w.draw(canvas, 20.0)
    assert canvas.get_at((int(w.target[0]), int(w.target[1])))[:3] != (0, 0, 0)
    follow(w)
    w.draw(canvas, 500.0)
    rep = w.report({"fusion": {"offset_ms": 40, "side": 0.07, "pair": 0.05, "hold_s": 5.0, "gain": 0.9},
                    "noir_map": {"noir": "mapped"}, "grown_up": {"ok": True, "size": 0.42}})
    text = "\n".join(wk.describe(json.loads(json.dumps(rep))))
    assert "Walk finished." in text and "top left" in text and "NoIR map: made from the walk" in text
    assert "Grown-up size learned: 0.42" in text and "timing 40 ms" in text


def test_koi_pond_walk_last_prints_the_report(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    assert wk.main() == 1 and "No walk yet" in capsys.readouterr().out
    (tmp_path / "walk.json").write_text(json.dumps({"result": "finished", "stars": [], "advice": ["x"]}))
    assert wk.main() == 0 and "* x" in capsys.readouterr().out
    (tmp_path / "walk.json").write_text("{bad")
    assert wk.main() == 1


def test_the_pond_runs_a_walk_end_to_end(tmp_path, monkeypatch):
    """koi-pond walk in the running pond: the request file, stars drawn, a grown-up (the fake AI
    Camera) going to each, the NoIR (no map of its own) seeing their legs - the report, the
    NoIR's map from the walk, and the log."""
    import threading
    import time as real_time

    import pygame

    from koipond import app, camera, sensors, walk as walk_mod
    from koipond.geometry import Mapper, apply
    from test_noirmap import TO_CAM
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    monkeypatch.setattr(walk_mod.Walk, "INTRO", 0.5)
    monkeypatch.setattr(walk_mod.Walk, "DWELL", 0.4)
    path = tmp_path / "config.toml"
    path.write_text('[rest]\nnight = ""\n[camera]\nprocess = false\n[sensors]\nenabled = true\n'
                    '[weather]\nenabled = false\n[learn]\nvoice = false\n[align]\nenabled = false\n'
                    '[display]\nwidth = 960\nheight = 540\n')
    W, H = 960, 540
    Mapper((640, 480), (W, H), [[W / 640, 0, 0], [0, H / 480, 0], [0, 0, 1]]).save(tmp_path / "calibration.json")
    (tmp_path / "walk-request").write_text("start")
    made = []
    real_init = walk_mod.Walk.__init__

    def init(self, *a, **k):
        real_init(self, *a, **k)
        made.append(self)
    monkeypatch.setattr(walk_mod.Walk, "__init__", init)
    pos = {"x": W / 2, "y": H / 2}

    def walker():
        import signal
        real_time.sleep(1.5)
        os.kill(os.getpid(), signal.SIGUSR2)            # (what koi-pond walk does: the pond reads the request)
        while True:
            real_time.sleep(1 / 60)
            w = made[0] if made else None
            if w is None or w.target is None:
                continue
            tx, ty = w.target
            d = math.hypot(tx - pos["x"], ty - pos["y"])
            step = min(d, 600 / 60)
            if d:
                pos["x"] += (tx - pos["x"]) / d * step
                pos["y"] += (ty - pos["y"]) / d * step
    threading.Thread(target=walker, daemon=True).start()

    class FakeWorker:
        def __init__(self, cc, mapper, shared, *a, **k):
            self.shared = shared
            self.snapshot_request = types.SimpleNamespace(set=lambda *a: None, is_set=lambda: False)
            self.halt = threading.Event()
            self.check = camera.CheckLink()
            shared.set_status("ai")

        def run(self):
            while not self.halt.wait(1 / 30):
                self.shared.publish([(pos["x"] + 8, pos["y"], 20.0, 0, 0.4, 1.7)], "ai", real_time.monotonic())

        def start(self):
            threading.Thread(target=self.run, daemon=True).start()

        def stop(self):
            self.halt.set()

        def join(self, timeout=None):
            pass

    sent = {"last": 0.0}

    class FakeSock:
        def bind(self, addr):
            pass

        def setblocking(self, flag):
            pass

        def close(self):
            pass

        def recv(self, n):
            now = real_time.time()
            if now - sent["last"] < 1 / 25:
                raise BlockingIOError
            sent["last"] = now
            legs = []
            if pos["y"] > 0.45 * H:                       # (the NoIR sees the nearer half of the floor)
                for dx in (-5, 5):
                    c, r = apply(TO_CAM, pos["x"] + dx, pos["y"])
                    legs.append([round(c, 4), round(r, 4)])
            return json.dumps(dict(kind="touch", src="noir", time=now, map_id="auto", points=[], light=60,
                                   cam={"row": 0.9, "to": 1, "legs": legs, "touch": []})).encode()

    monkeypatch.setattr(camera, "CameraWorker", FakeWorker)
    monkeypatch.setattr(sensors.socket, "socket", lambda *a: FakeSock())
    monkeypatch.setattr(app, "setup", lambda *a, **k: pytest.fail("setup ran"))
    real_get = pygame.event.get
    t0 = real_time.monotonic()

    def get(*a, **k):
        out = list(real_get(*a, **k))
        if (tmp_path / "walk.json").exists() or real_time.monotonic() - t0 > 40:
            out.append(pygame.event.Event(pygame.QUIT))
        return out
    monkeypatch.setattr(pygame.event, "get", get)
    args = types.SimpleNamespace(config=str(path), windowed=True, no_camera=False, demo=False, debug=False,
                                 no_log=False, fps=30, frames=0, screenshot=None, scene="koi")
    assert app.run(args) == 0
    rep = json.loads((tmp_path / "walk.json").read_text())
    assert rep["result"] == "finished" and sum(s["reached"] for s in rep["stars"]) == 9
    assert all(s["ai_seen"] for s in rep["stars"])
    assert sum(s["noir_seen"] for s in rep["stars"]) == 0     # (no map yet during the walk: no lines of sight)
    assert sum(s["noir_pairs"] for s in rep["stars"]) > 0
    assert rep["noir_map"] == {"noir": "mapped"}
    assert json.loads((tmp_path / "noir-noir.json").read_text())["how"] == "walk"
    events = []
    for f in (tmp_path / "logs").glob("events-*.jsonl"):
        events += [json.loads(line) for line in open(f)]
    walks = [e for e in events if e["type"] == "walk"]
    assert [e["what"] for e in walks] == ["start", "end"] and walks[-1]["reached"] == 9
    assert any(e["type"] == "low_camera_mapped" and e["how"] == "walk" for e in events)
