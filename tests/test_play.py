"""Mouse, kid-proof keyboard, kids vs grown-ups, the weather badge."""
import json
import math
import os
import random
import signal
import sys
import time
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SDL_VIDEODRIVER"] = "dummy"

import pygame  # noqa: E402
import pytest  # noqa: E402

from koipond import app, config, people, stats, weather  # noqa: E402
from koipond.badge import WeatherBadge  # noqa: E402
from koipond.inputs import ESC, SPOTS, Keyboard, Pointer, RateLimit, new_stats  # noqa: E402
from koipond.people import POINTER, Kinds, Lesson  # noqa: E402
from koipond.scenes import EXTRA, SCENES, make_scene  # noqa: E402
from koipond.tracker import Person, PeopleTracker  # noqa: E402

SIZE = (960, 540)
DT = 1 / 30


@pytest.fixture(scope="module", autouse=True)
def _pygame():
    pygame.display.init()
    pygame.font.init()
    yield


def cfg(**over):
    c = config.load("/nonexistent")
    for key, val in over.items():
        sec, k = key.split("__")
        c[sec][k] = val
    return c


def key(sc, down=True, k=0, uni=""):
    return pygame.event.Event(pygame.KEYDOWN if down else pygame.KEYUP, key=k, scancode=sc, unicode=uni)


# ---------------------------------------------------------------------------- keyboard
def test_mashing_is_rate_limited_and_never_switches_or_quits():
    st = new_stats()
    kb = Keyboard(SIZE, cfg()["input"], st, random.Random(1))
    rng = random.Random(2)
    acts = []
    now = 0.0
    for _ in range(600):              # 10 s of a small person on the keyboard, ~300 presses/s
        now += 1 / 60
        held = rng.sample(list(range(4, 45)) + [224, 225, 226, 227, 76], 5)
        for sc in held:
            acts += kb.handle(key(sc), now)
        for sc in held:
            acts += kb.handle(key(sc, False), now)
        acts += kb.tick(1 / 60, now)
    kinds = {a[0] for a in acts}
    assert kinds <= {"splash", "mash"}, kinds
    splashes = sum(1 for a in acts if a[0] == "splash")
    assert splashes <= 10 * 10 + 15, splashes            # effects_per_second = 10, plus the burst
    assert 2 <= sum(1 for a in acts if a[0] == "mash") <= 4  # at most one every 3 s
    assert st["keys"] == 3000 and st["keys_dropped"] == 3000 - splashes
    for a in acts:
        if a[0] == "splash":
            assert 0 <= a[1] <= SIZE[0] and 0 <= a[2] <= SIZE[1]
    assert not kb.admin.open
    kb.tick(1 / 60, now + 3.0)
    assert kb.events and kb.events[0]["presses"] > 2000


def test_held_key_repeat_is_one_press():
    kb = Keyboard(SIZE, cfg()["input"], new_stats(), random.Random(1))
    a = kb.handle(key(20), 0.0) + kb.handle(key(20), 0.05) + kb.handle(key(20), 0.1)
    assert len(a) == 1


def test_tab_f1_end_requests_setup():
    kb = Keyboard(SIZE, cfg()["input"], new_stats(), random.Random(1))
    assert kb.handle(key(43), 0.0) == []
    assert kb.handle(key(58), 0.2) == []
    assert kb.handle(key(77), 0.4) == [("setup",)]


def test_keys_land_where_they_sit():
    kb = Keyboard(SIZE, cfg()["input"], new_stats(), random.Random(1))
    q, p, z, space = (kb._spot(s) for s in (20, 19, 29, 44))
    assert q[0] < p[0] and abs(q[1] - p[1]) < 1          # Q and P on the same row, Q on the left
    assert z[1] > q[1] and space[1] > z[1]               # Z below Q, the space bar along the bottom
    for u, v in SPOTS.values():
        assert 0 <= u <= 1 and 0 <= v <= 1


def test_grown_up_menu_needs_esc_held_alone():
    kb = Keyboard(SIZE, cfg()["input"], new_stats(), random.Random(1))
    now = 0.0
    kb.handle(key(ESC, k=pygame.K_ESCAPE), now)
    out = []
    for _ in range(int(3.2 * 30)):
        now += DT
        out += kb.tick(DT, now)
    assert ("admin_open",) in out and kb.admin.open
    kb.handle(key(ESC, False, k=pygame.K_ESCAPE), now)
    acts = kb.handle(key(31, k=pygame.K_2, uni="2"), now + 0.5)
    assert acts == [("scene_index", 1)] and not kb.admin.open
    # Esc held while mashing other keys never opens it
    kb2 = Keyboard(SIZE, cfg()["input"], new_stats(), random.Random(1))
    for sc in (ESC, 4, 5, 6):
        kb2.handle(key(sc, k=pygame.K_ESCAPE if sc == ESC else 0), 0.0)
    for i in range(200):
        kb2.tick(DT, i * DT)
    assert not kb2.admin.open


def test_mashing_closes_the_menu():
    kb = Keyboard(SIZE, cfg()["input"], new_stats(), random.Random(1))
    kb.admin.open, kb.admin.since = True, 0.0
    acts = []
    for i, sc in enumerate((4, 5, 6, 7, 8)):
        acts += kb.handle(key(sc), 0.05 * i)
    assert not kb.admin.open and not any(a[0] in ("quit", "next", "scene_index") for a in acts)


def test_without_kid_proofing_keys_are_commands():
    kb = Keyboard(SIZE, cfg(input__kid_proof=False)["input"], new_stats(), random.Random(1))
    assert kb.handle(key(ESC, k=pygame.K_ESCAPE), 0.0) == [("quit",)]
    assert kb.handle(key(17, k=pygame.K_n, uni="n"), 0.1) == [("next",)]


def test_rate_limit():
    r = RateLimit(5, 5)
    assert sum(r.take(0.0) for _ in range(20)) == 5
    assert sum(r.take(1.0) for _ in range(20)) == 5


# ---------------------------------------------------------------------------- mouse
def mouse(kind, **kw):
    return pygame.event.Event(kind, **kw)


def test_pointer_joins_in_like_a_person_and_leaves_when_idle():
    p = Pointer(SIZE, cfg()["input"], 1.0, new_stats())
    assert p.visitor() is None
    now = 0.0
    for i in range(30):
        now += DT
        p.handle(mouse(pygame.MOUSEMOTION, pos=(100 + i * 10, 200), rel=(10, 0), buttons=(0, 0, 0)), now)
        p.tick(DT, now)
    v = p.visitor()
    assert v is not None and v.cls == POINTER and abs(v.x - 390) < 1 and v.vx > 100
    for _ in range(int(25 / DT)):      # untouched for longer than idle_seconds
        now += DT
        p.tick(DT, now)
    assert p.visitor() is None
    s = p.take_session()
    assert s and s["distance_px"] >= 280


def test_pointer_buttons_wheel_and_middle_hold():
    p = Pointer(SIZE, cfg()["input"], 1.0, new_stats())
    pos = (300, 300)
    p.handle(mouse(pygame.MOUSEMOTION, pos=pos, rel=(1, 1), buttons=(0, 0, 0)), 0.0)
    assert p.handle(mouse(pygame.MOUSEBUTTONDOWN, pos=pos, button=1), 0.1) == [("press", 300, 300, 1)]
    rel = p.handle(mouse(pygame.MOUSEBUTTONUP, pos=pos, button=1), 0.2)
    assert rel[0][0] == "release" and rel[0][3] == 1
    assert p.handle(mouse(pygame.MOUSEBUTTONDOWN, pos=pos, button=4), 0.3) == []   # old-style wheel
    assert p.handle(mouse(pygame.MOUSEWHEEL, x=0, y=1, flipped=False), 0.3) == [("scroll", 300, 300, 1)]
    # a short middle click is a click; holding it is "next scene"
    p.handle(mouse(pygame.MOUSEBUTTONDOWN, pos=pos, button=2), 1.0)
    assert p.handle(mouse(pygame.MOUSEBUTTONUP, pos=pos, button=2), 1.2) == [("press", 300, 300, 2)]
    p.handle(mouse(pygame.MOUSEBUTTONDOWN, pos=pos, button=2), 2.0)
    out = []
    t = 2.0
    while t < 3.6:
        t += DT
        out += p.tick(DT, t)
    assert out == [("next",)]
    assert p.handle(mouse(pygame.MOUSEBUTTONUP, pos=pos, button=2), 3.7) == []


def test_click_mashing_is_limited():
    p = Pointer(SIZE, cfg()["input"], 1.0, new_stats())
    n = 0
    for i in range(200):
        n += len(p.handle(mouse(pygame.MOUSEBUTTONDOWN, pos=(10, 10), button=1), i * 0.01))
        p.handle(mouse(pygame.MOUSEBUTTONUP, pos=(10, 10), button=1), i * 0.01 + 0.005)
    assert n <= 8 * 2 + 12


@pytest.mark.parametrize("rot,expect", [(0, (1, 0)), (90, (0, 1)), (180, (-1, 0)), (270, (0, -1))])
def test_mouse_rotation(rot, expect):
    p = Pointer(SIZE, cfg(input__mouse_rotate=rot)["input"], 1.0, new_stats())
    a = p.map((480, 270))
    b = p.map((580, 270))      # the mouse moved right
    dx, dy = b[0] - a[0], b[1] - a[1]
    assert (round(dx / max(abs(dx), abs(dy))), round(dy / max(abs(dx), abs(dy)))) == expect


# ---------------------------------------------------------------------------- kids and grown-ups
def person(size, cls=0, pid=1):
    p = Person(pid, 100, 100, 40, 0.0, cls)
    p.sizes = [size] * 10
    return p


def test_kinds_by_size_with_hysteresis(tmp_path):
    k = Kinds(cfg()["people"], tmp_path, "ai")
    adult, kid, dog = person(0.45), person(0.15, pid=2), person(0.5, cls=17, pid=3)
    k.classify([adult, kid, dog])
    assert (adult.kind, kid.kind, dog.kind) == ("adult", "kid", None)
    adult.sizes = [0.28] * 10          # bends down a bit: still a grown-up (hysteresis)
    k.classify([adult])
    assert adult.kind == "adult"
    adult.sizes = [0.2] * 10           # crouching for a long while: now counts as a kid
    k.classify([adult])
    assert adult.kind == "kid" and adult.kinds_seen == {"adult", "kid"}
    assert person(0.4).kind is None    # nothing until classified


def test_forced_modes(tmp_path):
    k = Kinds(cfg()["people"], tmp_path, "ai")
    assert k.set_mode("kid") and not k.set_mode("kid")
    a = person(0.6)
    k.classify([a])
    assert a.kind == "kid" and k.audience() == "kid"
    people.write_mode(tmp_path, "adult")
    assert Kinds(cfg()["people"], tmp_path, "ai").mode == "adult"


def test_lessons_set_the_threshold(tmp_path):
    for what, size in (("adult", 0.5), ("kid", 0.2)):
        les = Lesson(what, "ai")
        for _ in range(30):
            les.feed([(1, 1, 30, 0, size * random.uniform(0.9, 1.1)), (1, 1, 30, 17, 0.9)])  # a dog is ignored
        assert not les.tick(5) and les.tick(16)
        res = les.finish(tmp_path)
        assert res["ok"] and abs(res["size"] - size) < 0.05
    k = Kinds(cfg()["people"], tmp_path, "ai")
    assert abs(k.threshold - math.sqrt(0.5 * 0.2)) < 0.02
    assert Kinds(cfg()["people"], tmp_path, "motion").threshold == 0.30  # taught per detector
    assert not Lesson("adult", "ai").finish(tmp_path)["ok"]               # nobody seen


def test_teach_request_file(tmp_path):
    (tmp_path / people.TEACH_FILE).write_text("kid\n")
    assert people.take_teach_request(tmp_path) == "kid"
    assert people.take_teach_request(tmp_path) is None


def test_tracker_keeps_sizes():
    tr = PeopleTracker()
    for i in range(50):
        ps = tr.update([(100 + i, 100, 40, 0, 0.4)], i * 0.05)
    assert len(ps[0].sizes) == 45 and ps[0].summary()["size_med"] == 0.4


# ---------------------------------------------------------------------------- scenes
@pytest.mark.parametrize("name", SCENES + EXTRA)
def test_every_scene_takes_mouse_and_keys(name):
    sc = make_scene(name, SIZE, cfg(), seed=3)
    surf = pygame.Surface(SIZE)
    tr = PeopleTracker()
    ptr = Person(0, 300, 300, 34, 0.0, POINTER)
    rng = random.Random(4)
    now = 0.0
    for i in range(400):
        now += DT
        x, y = 480 + 300 * math.sin(i / 30), 270 + 180 * math.cos(i / 41)
        ptr.x, ptr.y = x, y
        sc.pointer = (x, y)
        if i % 20 == 0:
            sc.press(x, y, rng.choice((1, 2, 3)))
        if i % 20 == 12:
            for b in (1, 3):
                sc.release(x, y, b, rng.uniform(-300, 600), rng.uniform(-100, 100))
        if i % 5 == 0:
            sc.scroll(x, y, rng.choice((-2, -1, 1, 2)))
        if i % 3 == 0:
            sc.splash(rng.uniform(0, 960), rng.uniform(0, 540), 0.6)
        if i % 90 == 0:
            sc.mash()
        sc.update(DT, tr.update([], now) + [ptr], now)
        if i % 40 == 0:
            sc.draw(surf)
    json.dumps(sc.state())
    json.dumps(sc.gauges())


def run_scene(sc, seconds, people_fn, t0=0.0):
    tr = PeopleTracker()
    now = t0
    for _ in range(int(seconds / DT)):
        now += DT
        sc.update(DT, people_fn(tr, now), now)
    return now


def test_koi_eat_the_food():
    sc = make_scene("koi", SIZE, cfg(), seed=5)
    sc.press(480, 270, 1)
    assert len(sc.pellets) >= 4
    run_scene(sc, 15, lambda tr, now: [])
    assert sc.counters["eaten"] >= 3 and len(sc.pellets) < 4


def test_koi_grow_for_grown_ups_and_come_quicker_for_kids():
    sc = make_scene("koi", SIZE, cfg(), seed=6)
    adult = person(0.5)
    adult.kind = "adult"
    adult.x, adult.y, adult.still_since = 480, 270, 0.0
    run_scene(sc, 8, lambda tr, now: [adult])
    near = min(sc.fish, key=lambda f: math.hypot(f.x - 480, f.y - 270))
    assert near.scale > 1.35 and near.length > near.base_length * 1.35
    run_scene(sc, 8, lambda tr, now: [], 8.0)
    assert all(f.scale < 1.1 for f in sc.fish)            # and shrink back when they leave

    def came(kind):
        s = make_scene("koi", SIZE, cfg(), seed=7)
        p = person(0.15 if kind == "kid" else 0.5)
        p.kind, p.x, p.y, p.still_since = kind, 480, 270, 0.0
        run_scene(s, 1.5, lambda tr, now: [p])
        return len(s.calm_spots)
    assert came("kid") == 1 and came("adult") == 0         # kids: koi come after 1.2 s; grown-ups: 2.5 s


def test_koi_adult_mode_without_camera_makes_big_koi():
    sc = make_scene("koi", SIZE, cfg(), seed=8)
    sc.audience = "adult"
    run_scene(sc, 8, lambda tr, now: [])
    assert all(f.scale > 1.35 for f in sc.fish)


def test_bubbles_grow_while_right_button_held():
    sc = make_scene("bubbles", SIZE, cfg(), seed=1)
    sc.pointer = (400, 300)
    sc.press(400, 300, 3)
    b = sc.blowing[0]
    run_scene(sc, 2.5, lambda tr, now: [])
    assert b.size >= 4 and math.hypot(b.x - 400, b.y - 300) < 2
    sc.release(400, 300, 3, 200, 0)
    assert sc.blowing is None and b.vx > 0 and b in sc.bubbles


def test_race_turbo_and_cones():
    sc = make_scene("race", SIZE, cfg(), seed=1)
    run_scene(sc, 8, lambda tr, now: [])
    car = sc.cars[0]
    v0 = car.v
    sc.press(car.x, car.y, 1)
    assert sc.cars[0].boost > 0 or min(sc.cars, key=lambda c: math.hypot(c.x - car.x, c.y - car.y)).boost > 0
    x, y, _ = sc.path.offset(100, 0)
    sc.press(x, y, 3)
    assert len(sc.cones) == 1
    sc.press(x, y, 3)                                     # right-click it again: picked up
    assert not sc.cones
    sc.scroll(0, 0, 3)
    assert sc.speed > 1.3 and sc.toast
    assert v0 >= 0


def test_trains_come_when_called():
    sc = make_scene("trains", SIZE, cfg(), seed=1)
    sc.trains.clear()
    sc.next_train = [50.0, 50.0]
    x, y, _ = sc.lines[1].at(sc.lines[1].length / 2)
    sc.press(x, y, 3)
    run_scene(sc, 1.0, lambda tr, now: [])
    assert any(t.line == 1 for t in sc.trains)


def test_bowling_with_the_mouse():
    sc = make_scene("bowling", SIZE, cfg(), seed=1)
    ptr = Person(0, sc.xf - 80, sc.yc, 34, 0.0, POINTER)
    sc.press(ptr.x, ptr.y, 1)
    assert sc.ball and sc.ball.holder == "pointer"
    run_scene(sc, 0.3, lambda tr, now: [ptr])
    assert sc.ball.holder is ptr
    sc.release(ptr.x, ptr.y, 1, 500, 10)
    assert sc.ball.state == "rolling" and sc.phase == "rolling"
    sc.scroll(0, 0, 2)
    assert sc.counters.get("steers") == 1


# ---------------------------------------------------------------------------- weather
FORECAST = {"utc_offset_seconds": -28800, "current": {"temperature_2m": 44.6, "weather_code": 63,
            "wind_speed_10m": 8.2, "is_day": 1},
            "daily": {"temperature_2m_max": [48.1], "temperature_2m_min": [39.0],
                      "precipitation_probability_max": [90], "sunrise": ["x"], "sunset": ["y"]}}


def fake_get(calls):
    def get(url, params, timeout=10):
        calls.append((url, params))
        if "ip-api" in url:
            return {"status": "success", "lat": 45.5, "lon": -122.7, "city": "Portland", "countryCode": "US"}
        if "geocoding" in url:
            return {"results": [{"name": "Portland", "latitude": 43.66, "longitude": -70.26, "admin1": "Maine",
                                 "country_code": "US"},
                                {"name": "Portland", "latitude": 45.52, "longitude": -122.68, "admin1": "Oregon",
                                 "country_code": "US"}]}
        return FORECAST
    return get


def test_locate():
    calls = []
    g = fake_get(calls)
    assert weather.locate("auto", g)["name"] == "Portland"
    assert weather.locate("Portland, Oregon", g)["lat"] == 45.52
    assert weather.locate("Portland", g)["lat"] == 43.66
    assert weather.locate(" 51.5, -0.12 ", g) == {"lat": 51.5, "lon": -0.12, "name": "", "country": ""}
    assert weather.units_for("auto", "US") == "imperial" and weather.units_for("auto", "GB") == "metric"


def test_forecast_and_ring_text():
    calls = []
    r = weather.forecast({"lat": 45.5, "lon": -122.7, "name": "Portland"}, "imperial", fake_get(calls))
    assert calls[-1][1]["temperature_unit"] == "fahrenheit"
    assert r["icon"] == "rain" and r["temp"] == 44.6 and r["rain"] == 90
    items = weather.ring_items(r, 1797600000)
    assert items[0] == "RAIN" and "HIGH 48°  LOW 39°" in items and "WIND 8 MPH" in items
    assert any("AM" in i or "PM" in i for i in items) and items[-1] == "PORTLAND"
    assert weather.ring_items(None)[-1] == "NO WEATHER YET"


def test_weather_service_caches_and_survives_no_internet(tmp_path):
    calls = []
    wc = cfg()["weather"]
    svc = weather.WeatherService(wc, tmp_path, get=fake_get(calls))
    rep, ms = svc.fetch_once()
    assert svc.current()["place"] == "Portland" and (tmp_path / "weather.json").exists()
    n = len(calls)
    svc.fetch_once()
    assert len(calls) == n + 1          # the location is cached: only the forecast again
    svc2 = weather.WeatherService(wc, tmp_path, get=fake_get([]))
    assert svc2.current()["temp"] == 44.6   # from the cache after a restart

    def offline(url, params, timeout=10):
        raise OSError("network unreachable")
    events = []
    dl = types.SimpleNamespace(event=lambda t, **kw: events.append((t, kw)))
    (tmp_path / "x").mkdir()
    svc3 = weather.WeatherService(wc, tmp_path / "x", dl, offline)
    svc3.start()
    time.sleep(0.3)
    svc3.stop()
    assert events and events[0][0] == "weather" and not events[0][1]["ok"]


def test_badge_floats_beside_a_grown_up_and_fades():
    b = WeatherBadge((1280, 720), cfg()["weather"], 720 / 540)
    adult = person(0.5)
    adult.x, adult.y, adult.kind = 200, 600, "adult"
    for _ in range(90):
        b.update(DT, [adult])
    assert b.alpha > 0.9
    d = math.hypot(b.x - adult.x, b.y - adult.y)
    assert adult.r + b.outer < d < adult.r + b.outer + 80
    assert b.outer <= b.x <= 1280 - b.outer and b.outer <= b.y <= 720 - b.outer
    want = math.degrees(math.atan2(adult.x - b.x, adult.y - b.y)) % 360
    assert abs((b.face - want + 180) % 360 - 180) < 10      # the middle faces them
    surf = pygame.Surface((1280, 720))
    b.draw(surf, weather.forecast({"lat": 0, "lon": 0, "name": "X"}, "metric", fake_get([])), time.time())
    assert pygame.transform.average_color(surf, pygame.Rect(int(b.x) - 60, int(b.y) - 60, 120, 120))[:3] != (0, 0, 0)
    assert b.covers(b.x, b.y)
    for _ in range(150):
        b.update(DT, [])
    assert b.alpha < 0.05 and not b.covers(b.x, b.y)
    b.draw(surf, None, time.time())


# ---------------------------------------------------------------------------- the app
def run_args(**kw):
    a = dict(config="/nonexistent", windowed=False, no_camera=True, demo=True, debug=False, no_log=False,
             fps=None, frames=600, screenshot=None, scene="koi")
    a.update(kw)
    return types.SimpleNamespace(**a)


def events(state):
    out = []
    for f in sorted((state / "logs").glob("events-*.jsonl")):
        out += [json.loads(line) for line in open(f)]
    return out


def test_app_survives_a_long_mash_and_mouse_play(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    real = pygame.event.get
    rng = random.Random(9)
    n = [0]

    def fake():
        out = list(real())
        f = n[0]
        n[0] += 1
        x, y = 480 + 300 * math.sin(f / 30), 270 + 200 * math.cos(f / 37)
        out.append(pygame.event.Event(pygame.MOUSEMOTION, pos=(x, y), rel=(1, 1), buttons=(0, 0, 0)))
        if f % 25 == 0:
            out.append(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=(x, y), button=rng.choice((1, 3))))
        if f % 25 == 10:
            out += [pygame.event.Event(pygame.MOUSEBUTTONUP, pos=(x, y), button=b) for b in (1, 3)]
        if f % 4 == 0:
            out.append(pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=rng.choice((-1, 1)), flipped=False))
        for _ in range(8):     # all the keys, all the time - including Esc, digits, N and Q
            sc = rng.choice(list(range(4, 45)) + [41, 224, 226])
            uni = {17: "n", 20: "q", 30: "1", 31: "2"}.get(sc, "")
            out.append(key(sc, k=pygame.K_ESCAPE if sc == 41 else 0, uni=uni))
            out.append(key(sc, False))
        return out
    monkeypatch.setattr(pygame.event, "get", fake)
    assert app.run(run_args()) == 0
    ev = events(tmp_path)
    types_ = [e["type"] for e in ev]
    assert 1 <= types_.count("scene") <= 2, "left-click scene changes remain rate limited"
    assert ev[-1]["type"] == "session_end" and ev[-1]["reason"] == "frames"


def test_scene_cooldown_does_not_write_a_second_scene_change(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    writes = []
    monkeypatch.setattr(app, "write_scene_file", lambda state, name: writes.append(name))
    monkeypatch.setattr(app.Interaction, "tick", lambda *a: [("scene", "lava"), ("next",)])
    assert app.run(run_args(frames=2, scene="koi")) == 0
    assert writes == ["lava"]


def test_mode_and_teach_requests_via_signal(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    real = pygame.event.get
    n = [0]

    def fake():
        n[0] += 1
        if n[0] == 30:
            people.write_mode(tmp_path, "adult")
            (tmp_path / people.TEACH_FILE).write_text("adult")
            os.kill(os.getpid(), signal.SIGUSR2)
        return real()
    monkeypatch.setattr(pygame.event, "get", fake)
    assert app.run(run_args(frames=120)) == 0
    ev = events(tmp_path)
    assert any(e["type"] == "mode" and e["mode"] == "adult" for e in ev)
    assert any(e["type"] == "teach" and e["error"] == "camera off" for e in ev)
    assert not (tmp_path / people.TEACH_FILE).exists()


def test_cli_has_the_new_commands(tmp_path, monkeypatch, capsys):
    from koipond import __main__ as cli

    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    assert cli.main(["console-restore"]) == 0      # nothing saved: a no-op

    def offline(url, params, timeout=10):
        raise OSError("no network here")
    monkeypatch.setattr(weather, "_get", offline)
    monkeypatch.setattr(weather.WeatherService.__init__, "__defaults__", (None, offline))
    assert cli.main(["weather", "--place", "Portland, Oregon"]) == 1
    assert "Couldn't get the weather for 'Portland, Oregon'" in capsys.readouterr().out


def test_console_guard_is_harmless_without_a_console(tmp_path):
    from koipond import console

    f = tmp_path / "not-a-tty"
    f.write_text("")
    g = console.ConsoleKeyboard(tmp_path, str(f))
    assert g.mute() is False
    g.restore()
    assert console.restore_saved(tmp_path) == 0


# ---------------------------------------------------------------------------- stats
def test_stats_split_kids_from_grown_ups():
    rng = random.Random(1)
    sizes = [rng.uniform(0.15, 0.2) for _ in range(20)] + [rng.uniform(0.38, 0.5) for _ in range(15)]
    sp = stats.split_sizes(sizes)
    assert sp["separated"] and sp["kids_n"] == 20 and 0.2 < sp["threshold"] < 0.38
    assert stats.split_sizes([0.3] * 5) is None


# ---------------------------------------------------------------------------- v2.2.1 fixes
def test_lost_key_ups_dont_wedge_the_keyboard():
    kb = Keyboard(SIZE, cfg()["input"], new_stats(), random.Random(1))
    for sc in (4, 5, 6, 7, 8, 9):          # six key-downs whose key-ups never arrive
        kb.handle(key(sc), 0.0)
    assert len(kb.down) == 6
    kb.tick(DT, 9.0)
    assert not kb.down                       # forgotten after Keyboard.STUCK seconds
    acts = kb.handle(key(4), 9.5)            # the same key works again, and it's not "mashing"
    assert acts and acts[0][0] == "splash"
    # a lost Esc key-up doesn't keep the grown-up menu armed for ever
    kb2 = Keyboard(SIZE, cfg()["input"], new_stats(), random.Random(1))
    kb2.handle(key(ESC, k=pygame.K_ESCAPE), 0.0)
    opened = []
    t = 0.0
    for _ in range(int(30 / DT)):
        t += DT
        opened += kb2.tick(DT, t)
    assert opened.count(("admin_open",)) <= 1


def test_a_mouse_that_drops_out_mid_click_lets_go():
    p = Pointer(SIZE, cfg()["input"], 1.0, new_stats())
    p.handle(mouse(pygame.MOUSEMOTION, pos=(200, 200), rel=(1, 1), buttons=(0, 0, 0)), 0.0)
    assert p.handle(mouse(pygame.MOUSEBUTTONDOWN, pos=(200, 200), button=3), 0.1)
    out = []
    t = 0.1
    for _ in range(int(25 / DT)):            # no button-up, no events at all
        t += DT
        out += p.tick(DT, t)
    rel = [a for a in out if a[0] == "release"]
    assert len(rel) == 1 and rel[0][3] == 3 and abs(rel[0][1] - 200) < 1e-6
    assert not p.buttons
    for _ in range(int(25 / DT)):
        t += DT
        p.tick(DT, t)
    assert p.visitor() is None and p.alpha < 0.05


def test_wheel_hold_next_scene_has_a_cooldown_and_can_be_off():
    def holds(ic, n):
        p = Pointer(SIZE, ic, 1.0, new_stats())
        out, t = [], 0.0
        for _ in range(n):                   # hold the wheel 1.5 s, let go, repeat
            p.handle(mouse(pygame.MOUSEBUTTONDOWN, pos=(9, 9), button=2), t)
            for _ in range(45):
                t += DT
                out += p.tick(DT, t)
            p.handle(mouse(pygame.MOUSEBUTTONUP, pos=(9, 9), button=2), t)
            t += 0.2
        return out.count(("next",))
    assert holds(cfg()["input"], 3) == 1     # three holds inside 5 s: one switch
    assert holds(cfg(input__mouse_next_scene=False)["input"], 3) == 0


def test_motion_filter_ignores_our_own_overlays():
    from koipond.inputs import Interaction

    inter = Interaction((1280, 720), cfg(), random.Random(1), 720 / 540)
    surf = pygame.Surface((1280, 720))
    inter.pointer.handle(mouse(pygame.MOUSEMOTION, pos=(300, 300), rel=(1, 1), buttons=(0, 0, 0)), 0.0)
    for i in range(30):
        inter.tick(DT, i * DT)
    inter.toast.show("Speed x1.3", 2.0)
    inter.draw(surf, 1.0, "auto")
    assert inter.covers(310, 300) and not inter.covers(900, 200)
    assert inter.covers(640, 680)            # the message along the bottom
    inter.keys.admin.open = True
    inter.draw(surf, 1.0, "auto")
    assert inter.covers(640, 360)


def test_metrics_dont_count_the_mouse_as_a_visitor():
    w = app._Window()
    sc = make_scene("test", SIZE, cfg(), seed=1)
    ptr = Person(0, 1, 1, 30, 0.0, POINTER)
    ptr.kind = "adult"
    w.add([ptr, person(0.5)], sc)
    s = w.summary()
    assert s["people_max"] == 1 and s["adults_max"] == 0


def test_demo_visitors_take_turns_as_kids_and_grown_ups():
    d = app.DemoVisitors(1280, 720, random.Random(3))
    sizes = []
    t = 0.0
    while t < 120:
        t += DT
        for pt in d.points(t, DT):
            sizes.append(round(pt[4], 2))
    assert any(s > 0.3 for s in sizes) and any(s < 0.3 for s in sizes)


def test_lesson_saves_under_the_detector_in_use(tmp_path):
    les = Lesson("adult", "ai")
    les.feed([(1, 1, 30, -1, 0.5)] * 30)
    res = les.finish(tmp_path, "motion")     # the camera fell back to motion detection meanwhile
    assert res["ok"] and "motion" in people.load_learned(tmp_path)


def test_weather_errors_are_readable():
    def bad(url, params, timeout=10):
        return {"error": True, "reason": "Latitude must be in range of -90 to 90°."}
    with pytest.raises(RuntimeError, match="Latitude must be"):
        weather.forecast({"lat": 99, "lon": 0}, "metric", bad)


def test_forgotten_cones_are_picked_up():
    sc = make_scene("race", SIZE, cfg(), seed=1)
    x, y, _ = sc.path.offset(100, 0)
    sc.press(x, y, 3)
    assert sc.cones
    run_scene(sc, sc.CONE_SECONDS + 2, lambda tr, now: [])
    assert not sc.cones


def test_bowling_right_click_starts_a_new_game_not_a_17_pin_frame():
    sc = make_scene("bowling", SIZE, cfg(), seed=2)
    sc.demo = False
    sc.game.add(7)                            # first ball of frame 1: 7 down
    sc.phase, sc.ball = "ready", None
    sc.press(500, 300, 3)
    assert sc.game.frames[0] == [] and sc.game.frame == 0 and sc.standing_before == 10


def test_clicking_all_afternoon_cant_fill_the_floor_with_bubbles():
    sc = make_scene("bubbles", SIZE, cfg(), seed=1)
    for i in range(2000):
        sc.press(5 + (i * 37) % 950, 5 + (i * 53) % 530, 1)
    assert len(sc.bubbles) <= sc.target * 2.5 + 3   # (a burst can add up to 3 just under the cap)


def test_console_is_muted_on_the_real_kms_driver_name():
    ic = cfg()["input"]
    assert app.should_mute_console(ic, False, False, "KMSDRM")      # what SDL actually reports
    assert app.should_mute_console(ic, False, False, "kmsdrm")
    assert not app.should_mute_console(ic, True, False, "KMSDRM")   # a desktop window
    assert not app.should_mute_console(ic, False, False, "x11")
    assert not app.should_mute_console(cfg(input__kid_proof=False)["input"], False, False, "KMSDRM")


def test_mouse_follows_a_flipped_or_cpu_scaled_picture():
    from koipond.display import Display

    d = Display.__new__(Display)                     # no real screen needed for the maths
    d.size, d.flip = (1280, 720), (True, False)
    d.screen = pygame.Surface((1920, 1080))          # CPU-scaled: the screen is bigger than the canvas
    assert d.to_canvas((1920, 0)) == (0.0, 0.0)      # mirrored back, and scaled down
    assert d.to_canvas((960, 540)) == (640.0, 360.0)
    p = Pointer((1280, 720), cfg()["input"], 1.0, new_stats(), d.to_canvas)
    p.handle(mouse(pygame.MOUSEMOTION, pos=(1440, 540), rel=(1, 0), buttons=(0, 0, 0)), 0.0)
    a = p.x
    p.handle(mouse(pygame.MOUSEMOTION, pos=(1500, 540), rel=(1, 0), buttons=(0, 0, 0)), 0.1)
    assert p.x < a                                   # the screen moved right = the canvas moved left


def test_no_clock_until_the_pi_knows_the_time():
    items = weather.ring_items(None, 1797600000, clock_ok=False)
    assert items == ["NO WEATHER YET"] and weather.clock_text(None, 0, clock_ok=False) == "--:--"


def test_signals_during_start_up_dont_kill_it(tmp_path, monkeypatch):
    """`koi-pond scene x` right after a (slow) start must not kill the pond, and a stop request
    during start-up must still end it cleanly."""
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    from koipond import scenes as scenes_mod

    real = scenes_mod.make_scene

    def slow_build(name, *a, **kw):
        os.kill(os.getpid(), signal.SIGUSR2)   # arrives while the first scene is being built
        os.kill(os.getpid(), signal.SIGUSR1)
        return real(name, *a, **kw)
    monkeypatch.setattr(app, "make_scene", slow_build)
    assert app.run(run_args(frames=30)) == 0
    ev = events(tmp_path)
    assert ev[-1]["type"] == "session_end" and ev[-1]["reason"] == "frames"

    def stop_build(name, *a, **kw):
        os.kill(os.getpid(), signal.SIGTERM)
        return real(name, *a, **kw)
    monkeypatch.setattr(app, "make_scene", stop_build)
    app.run(run_args(frames=3000))
    ev = events(tmp_path)
    assert ev[-1]["type"] == "session_end" and ev[-1]["reason"] == "signal" and ev[-1]["frames"] == 0


def test_a_stale_teach_request_is_dropped_at_start(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    (tmp_path / people.TEACH_FILE).write_text("adult")
    assert app.run(run_args(frames=5)) == 0
    assert not (tmp_path / people.TEACH_FILE).exists()


def test_coordinates_pick_sensible_units():
    g = fake_get([])
    assert weather.locate("45.52, -122.68", g)["country"] == "US"        # Portland, Oregon
    assert weather.locate("61.2, -149.9", g)["country"] == "US"          # Anchorage
    assert weather.locate("51.5, -0.12", g)["country"] == ""             # London
    with pytest.raises(RuntimeError):
        weather.locate("-122.68, 45.52", g)                              # the wrong way round


def test_a_hung_camera_thread_restarts_the_pond():
    cc = {"process": False}
    w = object()
    assert app.camera_stalled(w, cc, 100.0, "ai", now=100.0 + app.CAMERA_STALL + 1)
    assert not app.camera_stalled(w, cc, 100.0, "ai", now=150.0)                    # just quiet
    assert not app.camera_stalled(w, cc, 0.0, "ai", now=1000.0)                     # never started
    assert not app.camera_stalled(w, cc, 100.0, "camera error: x", now=1000.0)     # retrying anyway
    assert not app.camera_stalled(w, {"process": True}, 100.0, "ai", now=1000.0)   # restarts itself
    assert not app.camera_stalled(None, cc, 100.0, "ai", now=1000.0)


def test_tells_systemd_it_is_alive(tmp_path, monkeypatch):
    import socket as so

    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    path = str(tmp_path / "notify.sock")
    srv = so.socket(so.AF_UNIX, so.SOCK_DGRAM)
    srv.bind(path)
    srv.settimeout(2)
    monkeypatch.setenv("NOTIFY_SOCKET", path)
    assert app.run(run_args(frames=20)) == 0
    got = []
    try:
        while True:
            got.append(srv.recv(4096).decode())
    except so.timeout:
        pass
    srv.close()
    assert "READY=1" in got[0] and any("WATCHDOG=1" in g and "STATUS=koi" in g for g in got)


def test_squaring_up_lets_a_grown_up_tap_the_arrows_quickly():
    kb = Keyboard(SIZE, cfg()["input"], new_stats(), random.Random(1))
    kb.keystone = True
    acts, now = [], 0.0
    for _ in range(15):                       # the Up arrow, ten times a second
        acts += kb.handle(key(82, k=pygame.K_UP), now)
        acts += kb.handle(key(82, False, k=pygame.K_UP), now + 0.04)
        now += 0.1
    assert acts == [("keystone", "up")] * 15


def test_squaring_up_is_undone_by_a_small_person():
    kb = Keyboard(SIZE, cfg()["input"], new_stats(), random.Random(1))
    kb.keystone = True
    acts, now = [], 0.0
    for sc in (20, 26, 8, 21, 23, 28):        # q w e r t y, quickly
        acts += kb.handle(key(sc, uni=""), now)
        acts += kb.handle(key(sc, False, uni=""), now + 0.02)
        now += 0.08
    assert ("keystone", "cancel") in acts
