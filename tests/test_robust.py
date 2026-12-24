"""v2.2.2: damaged files, degenerate maths, extreme settings."""
import gzip
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SDL_VIDEODRIVER"] = "dummy"

import numpy as np  # noqa: E402
import pygame  # noqa: E402
import pytest  # noqa: E402

from koipond import config, geometry, stats  # noqa: E402
from koipond.scenes import make_scene  # noqa: E402

GOOD = np.array([[1.31, 0.08, 52.0], [-0.05, 1.22, 18.0], [0.00011, -0.00007, 1.0]])


def test_points_in_a_line_dont_make_a_mapping():
    cam = [(100, 100), (200, 100), (300, 100), (400, 100), (500, 100)]
    pond = [(150, 120), (300, 120), (450, 120), (600, 120), (750, 120)]
    try:
        H = geometry.find_homography(cam, pond)
    except ValueError:
        return
    assert geometry.homography_problem(H, (640, 480), (960, 540))   # if the solver didn't object


def test_believable_mappings_only():
    assert geometry.homography_problem(GOOD, (640, 480), (960, 540)) is None
    assert geometry.homography_problem(np.diag([1.5, 1.125, 1.0]), (640, 480), (960, 540)) is None
    fold = np.array([[1.5, 0, 0], [0, 1.125, 0], [-0.004, 0, 1.0]])   # the horizon is inside the view
    assert "horizon" in geometry.homography_problem(fold, (640, 480), (960, 540))
    tiny = np.diag([0.01, 0.01, 1.0])
    assert "size" in geometry.homography_problem(tiny, (640, 480), (960, 540))
    assert geometry.homography_problem(np.full((3, 3), np.nan), (640, 480), (960, 540))
    bowtie = geometry.find_homography([(0, 0), (640, 0), (640, 480), (0, 480)],
                                      [(0, 0), (960, 540), (960, 0), (0, 540)])
    assert geometry.homography_problem(bowtie, (640, 480), (960, 540))


@pytest.mark.parametrize("content", [
    '{"version": 1}',                                     # no homography
    '{"homography": [[1, 2], [3, 4]]}',                   # wrong shape
    '{"homography": [[NaN, 0, 0], [0, 1, 0], [0, 0, 1]]}',
    '{"homography": "x"}',
    '{"homography": [[1,0,0],[0,1,0],[0,0,1]], "camera_size": [0, 0]}',
    '[1, 2, 3]',
    '{"homography": [[1,0,0],[0,1,0],[0,0,1]',            # cut short
])
def test_a_damaged_calibration_falls_back_to_the_guess(tmp_path, content):
    p = tmp_path / "calibration.json"
    p.write_text(content)
    m = geometry.Mapper.load(p, (640, 480), (960, 540))
    assert not m.calibrated
    x, y = m.to_pond(320, 240)
    assert math.isfinite(x) and math.isfinite(y)


def test_calibration_is_saved_atomically(tmp_path):
    p = tmp_path / "calibration.json"
    geometry.Mapper((640, 480), (960, 540), GOOD).save(p, {"rms_error_px": 1.0})
    assert json.loads(p.read_text())["rms_error_px"] == 1.0
    assert not list(tmp_path.glob("*.tmp"))


def test_config_rejects_infinity_and_nan(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text("[pond]\nfish = inf\nfish_size = nan\n[display]\nfps = -inf\n[datalog]\nsnapshot_minutes = 0.25\n")
    c = config.load(p)
    assert c["pond"]["fish"] == config.load("/nonexistent")["pond"]["fish"]
    assert math.isfinite(c["pond"]["fish_size"]) and 5 <= c["display"]["fps"] <= 60
    assert c["datalog"]["snapshot_minutes"] == 0.5          # clamped into range (it used to stay 0)


def test_stats_survive_damaged_logs(tmp_path):
    d = tmp_path / "logs"
    d.mkdir()
    import datetime

    today = datetime.date.today().isoformat()
    yday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    (d / f"events-{yday}.jsonl.gz").write_bytes(gzip.compress(b'{"type":"scene"}\n')[:20] + b"\x00garbage")
    (d / f"events-{today}.jsonl").write_text(
        '{"type": "session_start", "sid": "a", "ts": 1, "config": {"camera": "oops"}}\n'
        '123\n[1, 2]\n"text"\n{"no": "type"}\n'
        '{"type": "visitor", "dwell_s": "long", "kinds_seen": 5, "ts": "x"}\n'
        '{"type": "session_end", "sid": "a", "runtime_s": null}\n{"type": "metr')
    (d / f"metrics-{today}.jsonl").write_text(
        '{"type": "metrics", "frames": 10, "frame_ms": {"p95": "slow"}, "sys": [], "camera": {"fps": "?"}}\n')
    s = stats.summarise(d, 7)
    stats.format_text(s)
    assert s["visitors"]["count"] == 1


def test_stats_survive_impossible_times(tmp_path):
    """A damaged timestamp (1e300) in any stream: the clock functions would throw on it."""
    import datetime
    d = tmp_path / "logs"
    d.mkdir()
    today = datetime.date.today().isoformat()
    (d / f"camera-{today}.jsonl").write_text('{"type": "light", "lux": 5, "ts": 1e300}\n')
    (d / f"events-{today}.jsonl").write_text(
        '{"type": "calibration", "ok": true, "ts": 1e20}\n{"type": "visitor", "dwell_s": 3, "ts": -1e300}\n')
    s = stats.summarise(d, 7)
    stats.format_text(s)
    assert s["visitors"]["count"] == 1


@pytest.mark.parametrize("size", [(160, 90), (100, 1000), (1000, 100)])
def test_tiny_and_thin_pictures(size):
    pygame.display.init()
    cfg = config.load("/nonexistent")
    for name in ("koi", "bubbles", "race", "trains", "bowling", "test"):
        sc = make_scene(name, size, cfg, seed=1)
        sc.update(1 / 30, [], 1 / 30)
        sc.draw(pygame.Surface(size))


def test_pond_distances_follow_the_picture_size():
    cfg = config.load("/nonexistent")
    small = make_scene("koi", (960, 540), cfg, seed=1)
    big = make_scene("koi", (1920, 1080), cfg, seed=1)
    assert abs(big.scare_radius / small.scare_radius - 2.0) < 1e-6
    assert abs(big.footstep / small.footstep - 2.0) < 1e-6


def test_check_config(tmp_path, capsys):
    p = tmp_path / "c.toml"
    p.write_text("[pond]\nfish = 12\n")
    assert config.check(p) == 0
    p.write_text("[pond]\nfish = 9999\nbogus = 1\n")
    assert config.check(p) == 1
    p.write_text("[pond]\nfish = 12\n[camera\n")
    assert config.check(p) == 2
    assert "mistake" in capsys.readouterr().out


def test_a_typo_keeps_the_last_settings_that_worked(tmp_path, monkeypatch):
    """One typo used to reset every setting - a ceiling projector's flip_x included."""
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path / "state"))
    (tmp_path / "state").mkdir()
    p = tmp_path / "config.toml"
    monkeypatch.setattr(config, "DEFAULT_PATH", str(p))
    monkeypatch.delenv("KOI_CONFIG", raising=False)
    p.write_text("[display]\nflip_x = true\n[pond]\nfish = 12\n")
    assert config.load()["display"]["flip_x"] is True
    p.write_text("[display]\nflip_x = true\n[pond\nfish = 14\n")      # a typo while editing
    c = config.load()
    assert c["display"]["flip_x"] is True and c["pond"]["fish"] == 12
    # other files (tests, --config experiments) are never remembered
    q = tmp_path / "other.toml"
    q.write_text("[pond]\nfish = 3\n")
    config.load(q)
    assert "fish = 12" in (tmp_path / "state" / config.GOOD).read_text()
    assert (tmp_path / "state" / config.GOOD).stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("body", ['[floor]\nsurface = ["hardwood"]\n', '[floor]\nsurface = { a = 1 }\n',
                                  '[display]\nprofile = ["pi4"]\n', '[display]\nprofile = 4\n'])
def test_a_list_where_a_word_belongs_doesnt_crash_loading(tmp_path, body):
    p = tmp_path / "c.toml"
    p.write_text(body)
    c = config.load(p)
    assert c["floor"]["surface"] == "carpet" and isinstance(c["display"]["profile"], str)
    assert config.check(p) == 1
