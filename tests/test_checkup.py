"""The nightly checkup, the morning note, and the learned settings' safety net."""
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from koipond import checkup as ck  # noqa: E402
from koipond.checkup import Checkup, Day  # noqa: E402
from koipond.safety import Safety  # noqa: E402


@pytest.fixture(autouse=True)
def utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.delenv("TZ")
    time.tzset()


def at(day, hhmm):
    """Unix time of 2026-12-<day> HH:MM UTC."""
    import calendar
    h, m = map(int, hhmm.split(":"))
    return calendar.timegm((2026, 12, day, h, m, 0))


def sub(tmp_path, name):
    (tmp_path / name).mkdir()
    return tmp_path / name


def window(day, **over):
    kw = dict(span=15.0, awake=True, camera_expected=True, camera_ok=True, cam_fps=29.5, inference_hz=29.0,
              render_fps=58.0, temp_c=61.0, power_bad=False, floor_expected=True, floor_heard=True,
              floor_problems=[], fusion={"lone": 20, "unmatched": 2, "pairs": 15, "side_med": 0.02},
              lens={"ai": "clean", "floor": "clean"})
    kw.update(over)
    day.window(**kw)


def test_a_days_numbers():
    d = Day()
    for _ in range(40):
        window(d)
    for _ in range(20):
        window(d, floor_heard=False, camera_ok=False)
    d.aligned({"ok": True, "moved": False, "error_px": 2.0, "peaks": [80] * 12, "display_lag_ms": 48.0}, 3.0)
    d.aligned({"ok": True, "moved": True, "error_px": 14.0, "peaks": [70] * 12, "display_lag_ms": 52.0}, 300.0)
    d.aligned({"ok": False, "aborted": "someone came onto the floor"}, 3.0)
    n = d.numbers()
    assert n["cam_fps"] == 29.5 and n["render_fps"] == 58.0
    assert n["floor_heard_share"] == pytest.approx(40 / 60, abs=1e-3) and n["floor_quiet_h"] == pytest.approx(0.1)
    assert n["camera_down_share"] == pytest.approx(1 / 3, abs=1e-3)
    assert n["match_share"] == 0.9 and n["gap"] == 0.02
    assert (n["aligned"], n["realigned"], n["align_failed"]) == (1, 1, 0)
    assert n["projector"] == 80          # (only the dim room's dots)
    assert n["lag_ms"] == 50.0
    again = Day(json.loads(json.dumps(d.to_json())))
    assert again.numbers()["cam_fps"] == 29.5 and len(again.align) == 2
    assert Day({"cam_fps": ["x", 1e99], "counts": {"a": -1}, "lens": {"ai": "weird"}}).numbers()["power_bad"] == 0


def test_problems_whatever_is_usual():
    p = ck.problems({"align_failed": 4, "realigned": 2, "floor_heard_share": 0.5, "floor_quiet_h": 3.0,
                     "floor_problems": ["floor_dark", "floor_quiet"], "lens": {"floor": "smudged", "ai": "blocked"},
                     "power_bad": 2, "starts": 4, "camera_restarts": 2, "camera_down_share": 0.3})
    text = " ".join(p)
    assert "moved 2 times" in text and "quiet for about 3 hours" in text and "infrared" in text
    assert "lens of the floor camera looks smudged" in text and "covering the camera on the projector" in text
    assert "started 4 times" in text and "stuck 2 times" in text and "part of the day" in text
    assert "couldn't find the picture" not in text           # (it did line up: realigned)
    assert ck.problems({"align_failed": 3, "aligned": 0, "realigned": 0})
    assert ck.problems({}) == []


def test_worse_than_usual():
    hist = [{"numbers": {"projector": 100.0, "lag_ms": 50.0, "cam_fps": 30.0, "render_fps": 58.0,
                         "match_share": 0.9}} for _ in range(5)]
    w = ck.worse({"projector": 70.0, "lag_ms": 90.0, "cam_fps": 20.0, "render_fps": 40.0, "match_share": 0.7}, hist)
    text = " ".join(w)
    assert "30% dimmer" in text and "90 ms, usually 50" in text and "20 pictures" in text
    assert "fewer frames" in text and "agreed less" in text
    assert ck.worse({"projector": 90.0, "lag_ms": 60.0, "cam_fps": 28.0, "render_fps": 55.0,
                     "match_share": 0.85}, hist) == []
    assert ck.worse({"projector": 10.0}, hist[:2]) == []      # (three checkups needed first)


def test_when_it_runs(tmp_path):
    c = Checkup(tmp_path, {"checkup": "auto"}, night=(19 * 60, 7 * 60))
    assert c.at == 19 * 60
    c.last_align = at(26, "08:00")
    assert c.tick(at(26, "17:30")) is None
    assert c.tick(at(26, "18:05")) == "align"           # (no dot check for six hours)
    assert c.tick(at(26, "18:30")) is None              # (asked once)
    assert c.tick(at(26, "19:00")) == "run"
    rep = c.run(at(26, "19:00"))
    assert rep["date"] == "2026-12-26" and c.tick(at(26, "22:00")) is None
    assert c.tick(at(27, "19:01")) == "run"
    fresh = Checkup(tmp_path, {"checkup": "auto"}, night=(19 * 60, 7 * 60))
    assert fresh.done == "2026-12-26" and fresh.last()["date"] == "2026-12-26"
    assert Checkup(tmp_path, {"checkup": "auto"}).at == 21 * 60
    assert Checkup(tmp_path, {"checkup": "20:15"}).at == 20 * 60 + 15
    assert Checkup(tmp_path, {"checkup": "off"}).tick(at(27, "23:00")) is None
    assert Checkup(tmp_path, {"checkup": "25:00"}).at == 21 * 60


def test_a_restart_keeps_the_days_numbers(tmp_path):
    c = Checkup(tmp_path, {})
    for _ in range(30):
        window(c.day)
    c.save(force=True)
    c2 = Checkup(tmp_path, {})
    assert c2.day.counts["windows"] == 30 and c2.day.counts["starts"] == 2
    rep = c2.run(at(26, "21:00"))
    assert rep["numbers"]["starts"] == 2 and c2.day.counts == {}
    pre = c2.preview(at(26, "22:00"), extra={"version": "x"})
    assert pre["now"] and pre["version"] == "x" and len(c2.history) == 1
    c2.forget()
    assert Checkup(tmp_path, {}).history == []


def test_the_morning_note(tmp_path):
    c = Checkup(tmp_path, {"morning": "always"}, night=(19 * 60, 7 * 60))
    for _ in range(30):
        window(c.day)
    c.day.aligned({"ok": True, "moved": False, "error_px": 2.0, "peaks": [80] * 12, "display_lag_ms": 48.0}, 3.0)
    c.run(at(26, "19:00"))
    assert c.morning(at(26, "19:05")) is None            # (night hours)
    assert c.morning(at(27, "06:30")) is None            # (still night)
    text, prio = c.morning(at(27, "07:05"), update={"t": at(27, "03:40"), "kept": True, "to": "2.15.1"})
    assert prio == "low" and text.startswith("All good last night") and "48 ms" in text and "2.15.1" in text
    assert c.morning(at(27, "08:00")) is None            # (once)
    # Something to look at: always sent, at the normal priority
    c2 = Checkup(sub(tmp_path, "x"), {"morning": "problems"})
    for _ in range(30):
        window(c2.day, lens={"floor": "smudged"})
    c2.run(at(27, "21:00"))
    assert c2.morning(at(27, "21:30")) is None           # (made this evening: tomorrow)
    text, prio = c2.morning(at(28, "07:00"))
    assert prio == "default" and "smudged" in text and text.startswith("One thing")
    c3 = Checkup(sub(tmp_path, "y"), {"morning": "problems"})
    c3.run(at(27, "21:00"))
    assert c3.morning(at(28, "07:30")) is None           # (all good, and only problems wanted)
    c4 = Checkup(sub(tmp_path, "z"), {"morning": "off"})
    c4.run(at(27, "21:00"))
    assert c4.morning(at(28, "07:30")) is None


def test_the_command_line_view(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    assert ck.main([]) == 0 and "No checkup yet" in capsys.readouterr().out
    c = Checkup(tmp_path, {})
    for _ in range(30):
        window(c.day, lens={"ai": "smudged"})
    c.run(at(26, "21:00"))
    (tmp_path / "fusion.json").write_text(json.dumps({"offset_ms": 40, "side": 0.09, "pair": 0.06,
                                                      "hold_s": 4.5, "gain": 0.9}))
    assert ck.main([]) == 0
    out = capsys.readouterr().out
    assert "one thing to look at" in out and "blurry" in out and "+40 ms" in out
    assert ck.main(["now"]) == 1


# --------------------------------------------------------------------------- the safety net
def _learned(state, offset=0, bright=0.5):
    (state / "fusion.json").write_text(json.dumps({"offset_ms": offset, "side": 0.1, "pair": 0.07,
                                                   "hold_s": 6.0, "gain": 1.0, "saved": time.time()}))
    (state / "referee.json").write_text(json.dumps({"bright": bright, "dim": 0.5, "base": 0.5}))


def test_the_safety_net_goes_back_when_learning_made_it_worse(tmp_path):
    s = Safety(tmp_path)
    _learned(tmp_path)
    good = {"match_share": 0.9, "gap": 0.02, "lone": 900}
    for d in range(20, 24):
        assert s.nightly(f"2026-12-{d}", good, at(d, "19:00")) == {"kept": f"2026-12-{d}"}
    assert [d for d, _, _ in s.days()][-1] == "2026-12-23"
    # The same settings, a bad day (the room, not the learning): nothing to go back to
    _learned(tmp_path)          # (saved again: only the "saved" time differs)
    assert s.nightly("2026-12-24", {"match_share": 0.6, "gap": 0.02, "lone": 900}, at(24, "19:00")) \
        == {"kept": "2026-12-24"}
    # Learning moved the timing, and the cameras agree much less: back to the last good day's
    _learned(tmp_path, offset=180)
    res = s.nightly("2026-12-25", {"match_share": 0.6, "gap": 0.05, "lone": 900}, at(25, "19:00"))
    assert res["rolled_back"] == "2026-12-23"
    assert json.loads((tmp_path / "fusion.json").read_text())["offset_ms"] == 0
    assert s.days()[-1][2]["bad"] is True
    # Changed again and still worse within three days: say so, don't go round in circles
    _learned(tmp_path, offset=150)
    assert s.nightly("2026-12-26", {"match_share": 0.55, "gap": 0.05, "lone": 900}, at(26, "19:00")) \
        == {"still_worse": True}
    assert json.loads((tmp_path / "fusion.json").read_text())["offset_ms"] == 150
    # Not enough children to judge by: kept, nothing more
    _learned(tmp_path, offset=0, bright=0.4)
    assert s.nightly("2026-12-27", {"match_share": 0.1, "lone": 20}, at(27, "19:00")) == {"kept": "2026-12-27"}


def test_the_safety_net_keeps_two_weeks_and_says_what_changed(tmp_path):
    s = Safety(tmp_path)
    _learned(tmp_path, offset=0, bright=0.5)
    for d in range(1, 21):
        s.nightly(f"2026-12-{d:02d}", {"match_share": 0.9, "lone": 900}, at(26, "19:00") - (26 - d) * 86400)
    assert len(s.days()) == 14
    _learned(tmp_path, offset=40, bright=0.42)
    (tmp_path / "noir-noir.json").write_text(json.dumps({"H": [[1, 0, 0], [0, 1, 0], [0, 0, 1]], "how": "walk"}))
    lines = s.summary(at(26, "19:00"))
    text = "\n".join(lines)
    assert "+40 ms (a week ago +0 ms)" in text and "0.42 (a week ago 0.50)" in text
    assert "from the setup walk" in text and "Keeps a child it lost for: 6.0 s\n" in text + "\n"


def test_the_running_pond_looks_after_itself(tmp_path, monkeypatch):
    """The whole loop: the floor camera's care messages, a checkup when it's due (with the safety
    net), `koi-pond checkup now` and the update's quick check through their request files, and the
    phone page's lines - and never an error from any of it."""
    import os
    import signal
    import threading
    import test_fusion
    from koipond import app

    monkeypatch.setattr(app, "QUICK_S", 1.0)
    calls = {"n": 0}
    real_tick = Checkup.tick

    def tick(self, wall=None):
        calls["n"] += 1
        return "run" if calls["n"] == 2 else real_tick(self, wall)
    monkeypatch.setattr(Checkup, "tick", tick)

    def ask():
        time.sleep(1.5)
        (tmp_path / "checkup-request").write_text("now\n")
        (tmp_path / "quickcheck-request").write_text("1\n")
        os.kill(os.getpid(), signal.SIGUSR2)
    threading.Thread(target=ask, daemon=True).start()
    _, _, rows, events, _ = test_fusion._run_pond(tmp_path, monkeypatch, seconds=6.0)
    logs = [e for e in events if e.get("type") == "log"]
    assert not [e for e in logs if "Looking after" in str(e.get("msg"))], logs
    assert [e for e in events if e.get("type") == "checkup"]
    rep = json.loads((tmp_path / "checkup.json").read_text())["reports"][-1]
    assert rep["numbers"]["starts"] == 1 and rep["numbers"]["cam_fps"] > 5 and "version" in rep
    now = json.loads((tmp_path / "checkup-now.json").read_text())
    assert now["now"] is True
    quick = json.loads((tmp_path / "quickcheck.json").read_text())
    assert quick["camera"] == "ai" and quick["camera_fps"] > 5 and quick["floor_cameras"] == 1
    assert (tmp_path / "learned").is_dir()           # (the safety net kept tonight's settings)
    assert json.loads((tmp_path / "care.json").read_text())["known"].keys() == {"noir"}   # (expected from now on)
