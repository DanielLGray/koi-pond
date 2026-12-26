"""Looking after the cameras: lenses, the floor camera's health, its clock."""
import json
import math
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from koipond.care import FloorCare, LensWatch, lens_measure  # noqa: E402
from koipond.sensors import ClockFix, Sensors  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
RNG = np.random.default_rng(7)


def blur(img, sigma):
    r = int(3 * sigma) + 1
    x = np.arange(-r, r + 1)
    k = np.exp(-x ** 2 / (2 * sigma ** 2))
    k /= k.sum()
    out = np.apply_along_axis(lambda m: np.convolve(m, k, "same"), 0, img)
    return np.apply_along_axis(lambda m: np.convolve(m, k, "same"), 1, out)


def room(seed=0):
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:240, 0:320]
    img = 60 + 40 * np.sin(xx / 20.0) + 30 * (yy > 120) + 20 * ((xx // 32 + yy // 32) % 2)
    return blur(img + rng.normal(0, 6, img.shape), 0.6)


# ------------------------------------------------------------------------------------- lenses
def test_a_blur_takes_the_finest_detail_and_a_cover_the_contrast():
    sharp = lens_measure(room())
    smudged = lens_measure(blur(room(), 1.5))
    covered = lens_measure(np.full((240, 320), 20.0) + RNG.normal(0, 1, (240, 320)))
    assert smudged[0] < 0.65 * sharp[0]                  # (detail)
    assert abs(smudged[1] - sharp[1]) < 0.1 * sharp[1]   # (the same contrast)
    assert covered[1] < 0.1 * sharp[1]
    big = lens_measure(np.repeat(np.repeat(room(), 2, 0), 2, 1))    # (a bigger picture: block means)
    assert big[0] > 0 and lens_measure(np.dstack([room()] * 3))[1] == pytest.approx(sharp[1], rel=0.01)
    with pytest.raises(ValueError):
        lens_measure(np.zeros((4, 4)))


def _fill(w, cam, key, start, hours, detail, contrast, rng):
    t = start
    for _ in range(hours):
        for k in range(6):
            w.add(cam, key, detail * rng.uniform(0.97, 1.03), contrast * rng.uniform(0.97, 1.03), t + k * 500)
        t += 3600
    return t


def test_lens_watch_learns_the_usual_picture_then_notices_a_smudge_and_a_cover(tmp_path):
    rng = np.random.default_rng(1)
    w = LensWatch(tmp_path / "lenses.json")
    t0 = 1_700_000_000 - 1_700_000_000 % 3600
    t = _fill(w, "ai", "koi/awake/bright", t0, 40, 0.75, 30.0, rng)     # (12 hours older than a day)
    assert w.verdict("ai", t) == "clean"
    t = _fill(w, "ai", "koi/awake/bright", t, 2, 0.75 * 0.55, 30.0, rng)      # a fingerprint
    assert w.verdict("ai", t) == "smudged"
    n = len(w.hours["ai"]["koi/awake/bright"])
    _fill(w, "ai", "koi/awake/bright", t, 1, 0.75 * 0.55, 30.0, rng)
    assert len(w.hours["ai"]["koi/awake/bright"]) == n          # (smudged hours aren't "usual")
    t = _fill(w, "ai", "koi/awake/bright", t + 3600, 2, 0.75 * 0.75, 30.0, rng)
    assert w.verdict("ai", t) == "smudged"                       # (not clean until it's well back)
    t = _fill(w, "ai", "koi/awake/bright", t, 2, 0.75, 30.0, rng)
    assert w.verdict("ai", t) == "clean"
    t = _fill(w, "ai", "koi/awake/bright", t, 2, 0.75, 6.0, rng)          # a sticker
    assert w.verdict("ai", t) == "blocked"
    w.save(t, force=True)
    again = LensWatch(tmp_path / "lenses.json")
    assert again.state["ai"] == "blocked" and len(again.hours["ai"]["koi/awake/bright"]) >= 12
    assert w.health()["ai"]["lens"] == "blocked"
    w.forget()
    assert LensWatch(tmp_path / "lenses.json").verdict("ai", t) is None


def test_daylight_contrast_says_nothing_about_a_low_cameras_lens():
    rng = np.random.default_rng(2)
    w = LensWatch()
    t0 = 1_700_000_000 - 1_700_000_000 % 3600
    t = _fill(w, "floor", "day", t0, 40, 0.6, 40.0, rng)
    t = _fill(w, "floor", "day", t, 2, 0.6, 15.0, rng)            # a cloudy afternoon
    assert w.verdict("floor", t) == "clean"
    t = _fill(w, "floor", "day", t, 2, 0.6 * 0.5, 15.0, rng)
    assert w.verdict("floor", t) == "smudged"


def test_lens_watch_waits_for_two_weeks_of_evidence_and_ignores_rubbish():
    w = LensWatch()
    w.add("ai", "k", float("nan"), 3.0, 1e9)
    w.add("ai", "k", 0.5, -1, 1e9)
    assert not w.recent
    rng = np.random.default_rng(3)
    t = _fill(w, "ai", "k", 1_700_000_000, 5, 0.75, 30.0, rng)
    assert w.verdict("ai", t) is None


# ------------------------------------------------------------------------------ the floor camera
def test_a_floor_camera_gone_quiet_is_missed_only_while_it_matters(tmp_path):
    fc = FloorCare(tmp_path / "care.json")
    t = 1_700_000_000.0
    assert fc.update(t, 3600, {"noir": t}, {"noir": {"light": 80.0}}, True, False) == []
    assert fc.expected() == 1
    # Quiet for 11 minutes: at night (nobody to play) nothing; while it's awake, the alert
    assert fc.update(t + 660, 3600, {}, {}, False, False) == []
    due = fc.update(t + 660, 3600, {}, {}, True, False)
    assert [k for k, _ in due] == ["floor_quiet"] and "small Pi" in due[0][1]
    assert fc.update(t + 660, 300, {}, {}, True, False) == []     # (the pond itself just started)
    fc.save(t, force=True)
    assert FloorCare(tmp_path / "care.json").expected() == 1        # (a restart still expects it)
    assert fc.update(t + 4 * 86400, 3600, {}, {}, True, False) == [] and fc.expected() == 0
    assert fc.current() == []


def test_a_dark_picture_power_trouble_and_a_wrong_clock():
    fc = FloorCare()
    t = 1_700_000_000.0
    kinds = lambda due: sorted(k for k, _ in due)       # noqa: E731
    for i in range(45):                                 # its usual dark-room picture, IR light on
        fc.update(t + i * 15, 3600, {"noir": t + i * 15}, {"noir": {"light": 90.0}}, True, True)
    t += 45 * 15
    seen = []
    for i in range(25):                                 # the IR light goes off: dim, not black
        now = t + i * 15
        seen += kinds(fc.update(now, 3600, {"noir": now}, {"noir": {"light": 25.0}}, True, True))
    assert "floor_dark" in seen
    assert fc.current() == ["floor_dark"]
    now += 15
    assert kinds(fc.update(now, 3600, {"noir": now}, {"noir": {"light": 90.0}}, True, True)) == []
    # Black in daylight (covered) counts too, after five minutes
    out = []
    for i in range(22):
        now += 15
        out += kinds(fc.update(now, 3600, {"noir": now}, {"noir": {"light": 3.0}}, True, False))
    assert "floor_dark" in out
    fc2 = FloorCare()
    h = {"light": 80.0, "volt": True, "temp": 60.0}
    assert kinds(fc2.update(t, 3600, {"noir": t}, {"noir": h}, True, False)) == []
    assert kinds(fc2.update(t + 15, 3600, {"noir": t + 15}, {"noir": h}, True, False)) == ["floor_power"]
    hot = {"light": 80.0, "temp": 84.0}
    fc3 = FloorCare()
    fc3.update(t, 3600, {"noir": t}, {"noir": hot}, True, False)
    assert kinds(fc3.update(t + 15, 3600, {"noir": t + 15}, {"noir": hot}, True, False)) == ["floor_power"]
    fc4 = FloorCare()
    first = None
    for i in range(130):                    # 32 minutes with its clock 4 s out (the relay fixing it)
        now = t + i * 15
        if "floor_clock" in kinds(fc4.update(now, 3600, {"noir": now},
                                             {"noir": {"light": 80.0, "clock_fix": 4.2}}, True, False)):
            first = i if first is None else first
    assert first == 120                     # (half an hour of it first)
    fc5 = FloorCare()
    out = []
    for i in range(130):
        now = t + i * 15
        out += kinds(fc5.update(now, 3600, {"noir": now}, {"noir": {"light": 80.0, "synced": False}}, True, False))
    assert "floor_clock" in out


# -------------------------------------------------------------------- what the pond receives
class _Scene:
    w, h = 960, 540

    def poke(self, x, y):
        pass


def _sensors(monkeypatch, messages):
    import koipond.sensors as sensors

    class Sock:
        def bind(self, addr):
            pass

        def setblocking(self, flag):
            pass

        def close(self):
            pass

        def recv(self, n):
            if not messages:
                raise BlockingIOError
            return json.dumps(messages.pop(0)).encode()
    monkeypatch.setattr(sensors.socket, "socket", lambda *a: Sock())
    return Sensors()


def test_the_pond_reads_the_floor_cameras_health(monkeypatch):
    now = time.time()
    msgs = [dict(kind="care", src="noir", time=now, points=[], light=70.5,
                 care={"temp": 55.25, "volt": False, "hot": False, "synced": True, "fps": 14.8,
                       "lens": [0.71, 31.5], "junk": "x"}),
            dict(kind="care", src="noir", time=now + 0.01, points=[], light=70.0,
                 care={"temp": "hot", "lens": [float("nan"), 3]}),
            dict(kind="touch", src="old", time=now, points=[], light=40.0)]
    s = _sensors(monkeypatch, msgs)
    s.poll(_Scene())
    assert set(s.heard) == {"noir", "old"}
    rep = s.care_report()
    assert rep["noir"] == {"light": 70.0}                  # (the latest; the bad fields left out)
    assert rep["old"] == {"light": 40.0}                   # (an older helper: its touch messages' light)
    assert s.take_lens() == [("noir", 0.71, 31.5, 70.5)] and s.take_lens() == []
    assert "care@noir" not in s.health()                   # (not a kind of event for diagnostics)


def test_messages_from_a_clock_far_out_are_dropped_but_noted(monkeypatch):
    now = time.time()
    msgs = [dict(kind="touch", src="noir", time=now - 7.0, points=[[0.5, 0.5]], light=40),
            dict(kind="noir", src="fixed", time=now, points=[], light=40, clock_fix=-3.5)]
    s = _sensors(monkeypatch, msgs)
    scene = _Scene()
    s.poll(scene, defer=True)
    assert not s.actions                                   # (too old: dropped, as before)
    rep = s.care_report()
    assert rep["noir"]["clock_fix"] == pytest.approx(7.0, abs=0.2)
    assert rep["fixed"]["clock_fix"] == -3.5 and "fixed" in s.heard


def test_the_relay_puts_a_wrong_clock_right():
    fix = ClockFix()
    t = 1_700_000_000.0
    line = json.dumps({"kind": "touch", "time": t, "points": []}).encode() + b"\n"
    assert fix(line, t + 0.02) is line                     # (in sync: left alone, byte for byte)
    behind = ClockFix()
    out = None
    for i in range(20):
        sent = t + i * 0.05
        delay = 0.01 + 0.03 * (i % 3)
        out = json.loads(behind(json.dumps({"kind": "touch", "time": sent - 5.0}).encode(), sent + delay))
        assert abs((sent + delay) - out["time"]) < 0.07      # (each line's delay beyond the smallest)
    assert out["clock_fix"] == pytest.approx(5.01, abs=0.02)
    # Back in sync (NTP arrived): it stops once the window has forgotten the old clock
    for i in range(300):
        sent = t + 1 + i * 0.05
        res = behind(json.dumps({"kind": "touch", "time": sent}).encode(), sent + 0.01)
    assert b"clock_fix" not in res and not behind.fixing
    big = ClockFix()
    pad = "x" * 2000
    raw = json.dumps({"kind": "touch", "time": t - 3.0, "pad": pad}).encode()
    out = big(raw, t)
    assert len(out) <= 2048 + 40 and b"clock_fix" not in out or len(out) <= 2048
    assert fix(b"not json", t) == b"not json" and fix(b'{"time": "x"}', t) == b'{"time": "x"}'


def test_the_relay_process_fixes_lines_on_their_way(tmp_path):
    import socket
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        rx.bind(("127.0.0.1", 8766))
    except OSError:
        pytest.skip("port 8766 busy")
    rx.settimeout(10)
    try:
        lines = "".join(json.dumps({"kind": "noir", "src": "noir", "time": time.time() - 30.0 + 0.01 * i}) + "\n"
                        for i in range(3))
        subprocess.run([sys.executable, "-m", "koipond.sensors"], input=lines.encode(), cwd=REPO, timeout=20,
                       check=True)
        got = [json.loads(rx.recv(4096)) for _ in range(3)]
    finally:
        rx.close()
    assert all(abs(time.time() - g["time"]) < 5 and g["clock_fix"] > 25 for g in got)


# ------------------------------------------------------------------------- the helper's side
def test_the_helpers_lens_sample_matches_the_ponds():
    sys.path.insert(0, str(REPO / "tools"))
    import floor_input as fi
    img = room()
    assert fi.lens_sample(img) == [lens_measure(img)[0], lens_measure(img)[1]]


def test_a_noir_helper_sends_its_pis_health(tmp_path):
    """The helper on its own Pi (--noir), with a stand-in camera and stand-in vcgencmd/timedatectl:
    every 3 s a care message with power, heat, the clock, its frame rate and a lens sample."""
    fake = tmp_path / "fake"
    (fake / "picamera2").mkdir(parents=True)
    (fake / "picamera2" / "__init__.py").write_text(textwrap.dedent('''
        import os, sys, time
        import numpy as np
        rng = np.random.default_rng(0)
        yy, xx = np.mgrid[0:480, 0:640]
        FLOOR = (60 + 40 * np.sin(xx / 30.0) + 30 * (yy > 240)).astype(np.uint8)
        class Picamera2:
            n = 0
            def __init__(self, i=0): pass
            def create_preview_configuration(self, main=None): return {}
            def configure(self, c): pass
            def start(self): pass
            def capture_array(self):
                Picamera2.n += 1
                if Picamera2.n > 160:
                    sys.stdout.flush(); os._exit(0)
                time.sleep(0.03)
                noisy = np.clip(FLOOR + rng.normal(0, 2, FLOOR.shape), 0, 255).astype(np.uint8)
                return np.dstack([noisy] * 3)
    '''))
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "vcgencmd").write_text("#!/bin/sh\necho throttled=0x50005\n")
    (bin_ / "timedatectl").write_text("#!/bin/sh\necho no\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    env = dict(os.environ, PYTHONPATH=str(fake), PATH=f"{bin_}:{os.environ['PATH']}")
    run = subprocess.run([sys.executable, str(REPO / "tools" / "floor_input.py"), "--noir", "--pipe",
                          "--map", str(tmp_path / "none.npy"), "--name", "noir"],
                         capture_output=True, text=True, timeout=60, env=env)
    msgs = [json.loads(line) for line in run.stdout.splitlines()]
    care = [m for m in msgs if m["kind"] == "care"]
    assert care, run.stderr[-600:]
    c = care[0]["care"]
    assert c["volt"] is True and c["hot"] is True and c["synced"] is False      # (0x50005: both, now)
    assert 5 < c["fps"] < 40 and len(c["lens"]) == 2 and c["lens"][1] > 5
    assert care[0]["src"] == "noir" and math.isfinite(care[0]["light"])
    assert all(len(line) <= 2048 for line in run.stdout.splitlines())
