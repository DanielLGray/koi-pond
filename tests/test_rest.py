"""v2.3.0: resting when nobody's there, night hours, the projector being switched off, log space."""
import json
import os
import sys
import time
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SDL_VIDEODRIVER"] = "dummy"
import pygame  # noqa: E402
import pytest  # noqa: E402

from koipond import app, config, datalog, rest, stats  # noqa: E402
from koipond.rest import AWAKE, NIGHT, OFF, RESTING, Rest, in_window, parse_window  # noqa: E402

DT = 1 / 30


def rc(**over):
    c = dict(config.DEFAULTS["rest"])
    c.update(over)
    return c


def at(hh, mm):
    """A wall-clock time today at hh:mm (local time)."""
    t = time.localtime()
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, hh, mm, 0, 0, 0, -1))


def run_for(r, seconds, now, seen=False, touched=False, wall=None, step=DT):
    changes = []
    end = now + seconds
    while now < end:
        now += step
        c = r.update(step, now, seen, touched, wall)
        if c:
            changes.append(c)
    return now, changes


def test_night_window_parsing():
    assert parse_window("") is None and parse_window("  ") is None
    assert parse_window("22:30-07:00") == (1350, 420)
    assert parse_window(" 9:05 - 17:45 ") == (545, 1065)
    for bad in ("22:30", "25:00-07:00", "22:60-07:00", "7-9", "22:30-22:30", "evening"):
        with pytest.raises(ValueError):
            parse_window(bad)
    w = parse_window("22:30-07:00")             # crosses midnight
    assert in_window(w, 23 * 60) and in_window(w, 0) and in_window(w, 6 * 60 + 59)
    assert not in_window(w, 7 * 60) and not in_window(w, 12 * 60) and not in_window(w, 22 * 60 + 29)
    d = parse_window("13:00-15:00")             # a nap, same day
    assert in_window(d, 14 * 60) and not in_window(d, 15 * 60) and not in_window(d, 12 * 60)


def test_rests_after_nobody_for_a_while_and_wakes_at_once():
    r = Rest(rc(after_minutes=1.0, brightness=0.3, fps=10))
    now, ch = run_for(r, 59, 0.0, seen=False)
    assert r.state == AWAKE and not ch and r.fps(60) == 60
    now, ch = run_for(r, 2, now)
    assert ch == [(AWAKE, RESTING)]
    assert r.fps(60) == 60, "still dimming: keep it smooth"
    now, _ = run_for(r, Rest.FADE_DOWN, now)
    assert abs(r.level - 0.3) < 1e-6 and r.fps(60) == 10 and r.fps(8) == 8 and not r.dark
    now, ch = run_for(r, 0.4, now, seen=True)   # someone walks in
    assert ch == [(RESTING, AWAKE)] and r.level == 1.0 and r.fps(60) == 60
    now, _ = run_for(r, 50, now)
    now, ch = run_for(r, 0.2, now, touched=True)  # a key, with nobody seen
    assert not ch and r.state == AWAKE
    now, _ = run_for(r, 59, now)
    assert r.state == AWAKE


def test_never_rests_with_after_minutes_zero():
    r = Rest(rc(after_minutes=0))
    run_for(r, 3600, 0.0, step=1.0)
    assert r.state == AWAKE and r.level == 1.0


def test_brightness_zero_rests_dark():
    r = Rest(rc(after_minutes=1.0, brightness=0.0))
    run_for(r, 60 + Rest.FADE_DOWN + 2, 0.0, step=0.1)
    assert r.state == RESTING and r.dark and r.fps(60) == Rest.DARK_FPS


def test_night_hours():
    r = Rest(rc(after_minutes=10.0, night="22:30-07:00"))
    day, night = at(12, 0), at(23, 0)
    now, ch = run_for(r, 5, 0.0, seen=True, wall=day)
    assert r.state == AWAKE and not ch
    now, ch = run_for(r, Rest.FADE_DOWN + 1, now, seen=True, wall=night)
    assert ch == [(AWAKE, NIGHT)], "people walking past don't keep it on at night"
    assert r.dark and r.fps(60) == Rest.DARK_FPS
    now, ch = run_for(r, 0.5, now, touched=True, wall=night)   # a grown-up presses a key
    assert ch == [(NIGHT, AWAKE)] and r.level == 1.0
    now, ch = run_for(r, 9 * 60, now, step=1.0, wall=night)
    assert r.state == AWAKE and not ch
    now, ch = run_for(r, 61, now, step=1.0, wall=night)
    assert ch == [(AWAKE, NIGHT)]
    now, ch = run_for(r, 1, now, wall=at(7, 0))                  # morning, nobody up yet
    assert ch == [(NIGHT, RESTING)]
    now, ch = run_for(r, 1, now, seen=True, wall=at(7, 1))
    assert ch == [(RESTING, AWAKE)]


def test_night_wakes_lets_people_wake_it():
    r = Rest(rc(after_minutes=10.0, night="22:30-07:00", night_wakes=True))
    night = at(23, 0)
    now, ch = run_for(r, 1, 0.0, seen=True, wall=night)
    assert r.state == AWAKE, "someone's there"
    now, ch = run_for(r, 11 * 60, now, step=1.0, wall=night)
    assert ch == [(AWAKE, NIGHT)]
    now, ch = run_for(r, 0.5, now, seen=True, wall=night)
    assert ch == [(NIGHT, AWAKE)]


def test_no_night_until_the_clock_is_set():
    r = Rest(rc(night="22:30-07:00"), clock_ok=lambda: False)   # a Pi just booted, offline
    run_for(r, 5, 0.0, wall=at(23, 0))
    assert r.state == AWAKE


def test_a_bad_night_setting_is_ignored():
    r = Rest(rc(night="whenever"))
    assert r.night is None
    run_for(r, 5, 0.0, wall=at(23, 0))
    assert r.state == AWAKE


def test_projector_off_goes_dark_at_once():
    r = Rest(rc())
    run_for(r, 1, 0.0)
    r.projector_off = True
    _, ch = run_for(r, DT, 1.0)
    assert ch == [(AWAKE, OFF)] and r.dark and r.level == 0.0 and r.fps(60) == Rest.DARK_FPS


def test_dimming_the_picture():
    surf = pygame.Surface((40, 20))
    surf.fill((200, 100, 50))
    r = Rest(rc())
    r.dim_canvas(surf)
    assert surf.get_at((5, 5))[:3] == (200, 100, 50)
    r.level = 0.5
    r.dim_canvas(surf)
    c = surf.get_at((5, 5))[:3]
    assert all(abs(a - b) <= 1 for a, b in zip(c, (100, 50, 25)))


def test_projector_watch(tmp_path):
    d = tmp_path / "card1-HDMI-A-1"
    d.mkdir()
    (d / "status").write_text("connected\n")
    w = rest.ProjectorWatch(1, "HDMI-A-1", sys_drm=str(tmp_path), every=2.0)
    assert w.poll(0.0) is None
    (d / "status").write_text("disconnected\n")
    assert w.poll(1.0) is None, "only every couple of seconds"
    assert w.poll(2.0) is None, "one reading could be a blink"
    assert w.poll(4.0) is False
    assert w.poll(6.0) is None
    (d / "status").write_text("connected\n")
    assert w.poll(8.0) is None
    (d / "status").write_text("disconnected\n")    # (off again: that one reading was a blink)
    assert w.poll(10.0) is None
    (d / "status").write_text("connected\n")
    assert w.poll(12.0) is None
    assert w.poll(14.0) is True
    (d / "status").unlink()
    assert w.poll(16.0) is None and w.poll(18.0) is None, "a missing file is no news"


def test_waiting_for_the_projector():
    answers = iter([[], [], [(1, "HDMI-A-1")]])
    pings, sleeps = [], []
    out = rest.wait_for_projector(lambda: next(answers), sleeps.append, lambda: False, lambda: pings.append(1))
    assert out == [(1, "HDMI-A-1")] and len(pings) == 2 and sleeps == [2.0, 2.0]
    stop = iter([False, False, True])
    assert rest.wait_for_projector(lambda: [], lambda s: None, lambda: next(stop), lambda: None) == []


def test_rest_settings_are_checked(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[rest]\nafter_minutes = -5\nbrightness = 3\nfps = 0\nnight = "25:00-07:00"\n')
    c = config.load(p)["rest"]
    assert c["after_minutes"] == 0 and c["brightness"] == 1.0 and c["fps"] == 1 and c["night"] == ""
    assert config.load("/nonexistent")["rest"]["night"] == ""


# ---------------------------------------------------------------------------- log space
def test_log_budget_fits_the_card(tmp_path, monkeypatch):
    GB = 1024 ** 3
    assert datalog.budget_mb({"max_mb": 750}, tmp_path) == 750
    for card, want in ((8, 200), (32, 655), (128, 2621), (512, 4000)):
        monkeypatch.setattr(datalog.shutil, "disk_usage",
                            lambda p, c=card: types.SimpleNamespace(total=c * GB, used=0, free=c * GB))
        assert abs(datalog.budget_mb({"max_mb": 0}, tmp_path / "not" / "made" / "yet") - want) < 1, card

    def broken(p):
        raise OSError("no")
    monkeypatch.setattr(datalog.shutil, "disk_usage", broken)
    assert datalog.budget_mb({"max_mb": 0}, tmp_path) == 200
    d = config.load("/nonexistent")["datalog"]
    assert d["max_mb"] == 0 and d["keep_days"] == 180


def test_frame_rate_counts_only_full_speed_time():
    fs = datalog.FrameStats()
    for _ in range(300):
        fs.add(1000 / 60, 1, 1, 1)          # 5 s at 60 fps, then 10 s resting (not added)
    s = fs.summary(15.0)
    assert 59 <= s["fps"] <= 61 and s["slow_frames"] == 0


def test_stats_show_hours_by_state(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    day = time.strftime("%Y-%m-%d")
    recs = [{"type": "metrics", "ts": time.time(), "window_s": 3600, "frames": 1000, "fps": 59.0,
             "rest": {"awake": 1800.0, "resting": 1800.0}},
            {"type": "metrics", "ts": time.time(), "window_s": 3600, "frames": 0, "fps": 0.0,
             "rest": {"night": 3600.0, "bogus": "x"}},
            {"type": "metrics", "ts": time.time(), "window_s": 60, "rest": "not a table"}]
    (logs / f"metrics-{day}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    (logs / f"events-{day}.jsonl").write_text(json.dumps({"type": "projector", "on": False, "ts": time.time()}) + "\n")
    s = stats.summarise(logs, days=1)
    assert s["rest"] == {"night": 1.0, "awake": 0.5, "resting": 0.5}
    assert s["sessions"]["no_display_events"] == 1
    assert "resting (dimmed) 0.5 h" in stats.format_text(s)


# ---------------------------------------------------------------------------- in the app
def run_args(**kw):
    a = dict(config="/nonexistent", windowed=False, no_camera=True, demo=False, debug=False, no_log=False,
             fps=None, frames=300, screenshot=None, scene="koi")
    a.update(kw)
    return types.SimpleNamespace(**a)


def events(state):
    out = []
    for f in sorted((state / "logs").glob("events-*.jsonl")):
        out += [json.loads(line) for line in open(f)]
    return out


def test_app_rests_and_dims(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path / "state"))
    p = tmp_path / "c.toml"
    p.write_text("[rest]\nafter_minutes = 0.02\nbrightness = 0.3\nfps = 10\n")
    monkeypatch.setattr(rest.Rest, "FADE_DOWN", 1.0)
    awake, dim = tmp_path / "awake.png", tmp_path / "dim.png"
    assert app.run(run_args(config=str(p), frames=40, screenshot=str(awake))) == 0
    assert app.run(run_args(config=str(p), frames=400, screenshot=str(dim))) == 0
    ev = events(tmp_path / "state")
    r = [e for e in ev if e["type"] == "rest"]
    assert r and r[0]["state"] == "resting" and r[0]["previous"] == "awake"
    lum = lambda f: sum(pygame.transform.average_color(pygame.image.load(str(f)))[:3])  # noqa: E731
    assert lum(dim) < 0.6 * lum(awake)


def test_app_goes_dark_with_the_projector_off_and_restarts_when_it_comes_back(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    from koipond import display

    real_init = display.Display.__init__

    def init(self, *a, **kw):
        real_init(self, *a, **kw)
        self.output = (1, "HDMI-A-1")
    monkeypatch.setattr(display.Display, "__init__", init)

    class FakeWatch:
        def __init__(self, card, conn):
            assert (card, conn) == (1, "HDMI-A-1")
            self.n = 0

        def poll(self, now):
            self.n += 1
            return {30: False, 200: True}.get(self.n)
    monkeypatch.setattr(rest, "ProjectorWatch", FakeWatch)

    assert app.run(run_args(frames=1000)) == 0
    ev = events(tmp_path)
    assert [e["on"] for e in ev if e["type"] == "projector"] == [False, True]
    assert [e["state"] for e in ev if e["type"] == "rest"] == ["projector_off"]
    assert ev[-1]["type"] == "session_end" and ev[-1]["reason"] == "projector_on"
    assert ev[-1]["frames"] < 300


def test_losing_the_screen_mid_run_is_a_display_error_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    from koipond.display import DisplayError

    real = pygame.display.flip
    n = [0]

    def flip():
        n[0] += 1
        if n[0] > 20:
            raise pygame.error("Could not set video mode")
        return real()
    monkeypatch.setattr(pygame.display, "flip", flip)
    with pytest.raises(DisplayError):
        app.run(run_args(frames=100))
    ev = events(tmp_path)
    assert any(e["type"] == "no_display" for e in ev)
    assert ev[-1]["type"] == "session_end" and ev[-1]["reason"] == "no_display"


def test_changing_one_setting_keeps_the_rest_of_the_file(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('# my pond\n[display]\nflip_x = true   # ceiling\n\n[rest]\nnight = "x # y"  # hours\nfps = 8\n\n'
                 '[weather]\nplace = "Leeds"')            # (no newline at the end)
    assert config.set_rest(p, "night", "21:00-06:30") == "Night hours: 21:00-06:30 (dark then; a key or the mouse wakes it)"
    assert config.set_rest(p, "rest", "15") == "Rests after 15 min with nobody around"
    text = p.read_text()
    assert '[rest]\nnight = "21:00-06:30"  # hours\nfps = 8\nafter_minutes = 15.0\n\n[weather]' in text
    assert text.startswith("# my pond\n[display]\nflip_x = true   # ceiling\n") and 'place = "Leeds"\n' in text
    c = config.load(p)
    assert c["display"]["flip_x"] and c["rest"]["night"] == "21:00-06:30" and c["rest"]["after_minutes"] == 15
    assert config.set_rest(p, "rest", "off") == "Never rests" and config.load(p)["rest"]["after_minutes"] == 0
    assert config.set_rest(p, "night", "off") == "Night hours: off" and config.load(p)["rest"]["night"] == ""
    for what, bad in (("night", "25:00-07:00"), ("night", "evening"), ("rest", "banana"), ("rest", "-3"),
                      ("rest", "nan"), ("rest", "99999")):
        before = p.read_text()
        with pytest.raises(ValueError):
            config.set_rest(p, what, bad)
        assert p.read_text() == before
    assert not list(tmp_path.glob("*.tmp"))


def test_changing_a_setting_in_an_old_config_without_the_section(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text("[pond]\nfish = 9\n")
    config.set_rest(p, "night", "22:00-07:00")
    assert p.read_text() == '[pond]\nfish = 9\n\n[rest]\nnight = "22:00-07:00"\n'
    q = tmp_path / "missing.toml"
    config.set_rest(q, "rest", "5")
    assert config.load(q)["rest"]["after_minutes"] == 5


def test_logs_give_way_when_the_card_is_nearly_full(tmp_path, monkeypatch):
    d = datalog.DataLog({"enabled": True, "max_mb": 1000, "keep_days": 180}, tmp_path)
    old = time.time() - 5 * 86400
    for i in range(10):
        f = tmp_path / f"detections-2026-01-{i + 10:02d}.jsonl.gz"
        f.write_bytes(b"x" * 100_000)
        os.utime(f, (old + i * 3600, old + i * 3600))
    real = datalog.shutil.disk_usage
    free = {"n": 10 * 1024 ** 3}
    monkeypatch.setattr(datalog.shutil, "disk_usage",
                        lambda p: types.SimpleNamespace(total=real(p).total, used=0, free=free["n"]))
    d._prune()
    assert len(list(tmp_path.glob("detections-*"))) == 10, "plenty of room: nothing goes"
    free["n"] = datalog.DataLog.RESERVE - 350_000     # someone filled the card up
    d._prune()
    left = sorted(p.name for p in tmp_path.glob("detections-*"))
    assert len(left) == 6 and left[0] == "detections-2026-01-14.jsonl.gz", "the oldest go first"
    d.close()


def test_a_twitching_mouse_doesnt_wake_it_but_a_hand_does(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    monkeypatch.setattr(rest.Rest, "FADE_DOWN", 0.5)
    p = tmp_path / "c.toml"
    p.write_text("[rest]\nafter_minutes = 0.02\n")
    real = pygame.event.get
    n = [0]

    def fake():
        out = list(real())
        n[0] += 1
        if n[0] % 90 == 0 and n[0] < 400:          # a 1-pixel twitch every 1.5 s
            out.append(pygame.event.Event(pygame.MOUSEMOTION, pos=(500, 300), rel=(1, 0), buttons=(0, 0, 0)))
        if 400 <= n[0] < 420:                       # someone slides the mouse slowly (~10 reports a frame)
            out += [pygame.event.Event(pygame.MOUSEMOTION, pos=(500 + n[0], 300), rel=(1, 0), buttons=(0, 0, 0))] * 10
        return out
    monkeypatch.setattr(pygame.event, "get", fake)
    assert app.run(run_args(config=str(p), frames=440)) == 0
    states = [e["state"] for e in events(tmp_path) if e["type"] == "rest"]
    assert states == ["resting", "awake"]
