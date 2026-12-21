"""The main loop with logging, the config checks and the tracker's visitor records."""
import json
import logging
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SDL_VIDEODRIVER"] = "dummy"

import pytest  # noqa: E402

from koipond import app, config  # noqa: E402
from koipond.tracker import PeopleTracker  # noqa: E402


def run_args(**kw):
    a = dict(config="/nonexistent", windowed=False, no_camera=True, demo=True, debug=True, no_log=False,
             fps=None, frames=900, screenshot=None)
    a.update(kw)
    return types.SimpleNamespace(**a)


def events(state):
    out = []
    for f in sorted((state / "logs").glob("events-*.jsonl")):
        out += [json.loads(line) for line in open(f)]
    return out


@pytest.mark.parametrize("profile", ["pi4", "pi3"])
def test_headless_demo_run_logs_a_session(tmp_path, monkeypatch, profile):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("KOI_PROFILE", profile)
    fps = config.load("/nonexistent")["display"]["fps"]
    assert app.run(run_args()) == 0
    ev = events(tmp_path)
    types_ = [e["type"] for e in ev]
    assert types_.count("session_start") == 1 and types_[-1] == "session_end"
    end = ev[-1]
    assert end["reason"] == "frames" and end["frames"] == 900 and abs(end["runtime_s"] - 900 / fps) < 0.1
    start = next(e for e in ev if e["type"] == "session_start")
    assert start["profile"] == profile and start["config"]["display"]["fps"] == fps
    assert any(e["type"] == "visitor" for e in ev), "demo visitors should be logged"
    assert not (tmp_path / "logs" / ".running").exists()


def test_display_failure_logged_once(tmp_path, monkeypatch):
    from koipond import display

    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))

    def broken(*a, **k):
        raise display.DisplayError("No display")

    monkeypatch.setattr(display, "Display", broken)
    for _ in range(3):
        with pytest.raises(display.DisplayError):
            app.run(run_args())
    ev = events(tmp_path)
    assert [e["type"] for e in ev].count("no_display") == 1
    assert "session_start" not in [e["type"] for e in ev]


def test_config_types_and_ranges_are_checked(tmp_path, caplog):
    p = tmp_path / "c.toml"
    p.write_text('[pond]\nfish = 12.0\nfish_size = "big"\nstyle = "neon"\nfish_brightness = 9\n'
                 '[camera]\nclasses = "person"\nthreshold = 1\n[nope]\nx = 1\n')
    with caplog.at_level(logging.WARNING):
        c = config.load(str(p))
    assert c["pond"]["fish"] == 12 and isinstance(c["pond"]["fish"], int)
    assert c["pond"]["fish_size"] == config.load("/nonexistent")["pond"]["fish_size"]  # bad type -> default
    assert c["pond"]["style"] == "water"          # bad choice -> default
    assert c["pond"]["fish_brightness"] == 2.0    # clamped
    assert c["camera"]["classes"] == ["person"]   # string -> list
    assert c["camera"]["threshold"] == 0.99 and isinstance(c["camera"]["threshold"], float)
    assert "Unknown config key nope" in caplog.text


def test_tracker_reports_departures():
    t = PeopleTracker(keep=0.5)
    now = 0.0
    for i in range(20):
        now += 0.07
        t.update([(100 + i * 8, 200, 40)], now)
    t.update([], now + 1.0)
    assert len(t.departed) == 1
    s = t.departed[0].summary()
    assert s["dwell_s"] > 1.0 and s["distance_px"] > 50 and s["pid"] == 1


def test_config_warnings_reach_the_event_log(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    bad = tmp_path / "bad.toml"
    bad.write_text("[pond]\nfish = \"lots\"\n")
    assert app.run(run_args(config=str(bad), frames=30)) == 0
    msgs = [e.get("msg", "") for e in events(tmp_path) if e["type"] == "log"]
    assert any("pond.fish" in m for m in msgs)


def test_playlist_persists_actual_scene_for_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    path = tmp_path / "config.toml"
    path.write_text('[scene]\nname="space"\nplaylist=["space","piano"]\nrotate_minutes=0.001\n')
    assert app.run(run_args(config=str(path), frames=8, fps=30)) == 0
    assert app.read_scene_file(tmp_path) == "piano"
