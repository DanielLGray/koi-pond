"""Regression tests for the review of the improve-pond branch (guided setup, scene clicks, tint,
photometric dimming, piano, the ssh helper...)."""
import json
import os
import random
import subprocess
import sys
import time
import types
from pathlib import Path

import numpy as np
import pygame
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

from koipond import app, setup as setup_mod  # noqa: E402
from koipond.config import load  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------ guided setup
def test_setup_runs_on_a_fresh_install_or_when_asked_not_after_an_update(tmp_path):
    assert setup_mod.due(tmp_path)                       # fresh: never set up, never calibrated
    (tmp_path / "calibration.json").write_text("{}")
    assert not setup_mod.due(tmp_path)                   # calibrated before guided setup existed
    setup_mod.request(tmp_path)
    assert setup_mod.due(tmp_path)                       # Tab, F1, End
    setup_mod.clear_request(tmp_path)
    setup_mod.clear_request(tmp_path)                    # (twice is fine)
    assert not setup_mod.due(tmp_path)


class _Display:
    def __init__(self):
        pygame.display.init()
        pygame.display.set_mode((64, 36))
        self.size = (640, 360)
        self.canvas = pygame.Surface(self.size)
        self.pg = pygame
        self.presented = 0

    def present(self):
        self.presented += 1


def test_setup_gives_up_waiting_for_a_key_and_keeps_the_watchdog_fed(tmp_path):
    pings = []
    t0 = time.monotonic()
    with pytest.raises(setup_mod.Skipped):
        setup_mod.run(_Display(), None, tmp_path, None, app.text, wait=0.3, ping=lambda: pings.append(1))
    assert time.monotonic() - t0 < 3 and len(pings) > 3
    assert not (tmp_path / setup_mod.MARKER).exists()
    with pytest.raises(setup_mod.Skipped):     # the service stopping
        setup_mod.run(_Display(), None, tmp_path, None, app.text, wait=None, stop=lambda: True)


def _run_args(**kw):
    a = dict(config="/nonexistent", windowed=True, no_camera=False, demo=False, debug=False, no_log=False,
             fps=None, frames=0, screenshot=None, scene="koi")
    a.update(kw)
    return types.SimpleNamespace(**a)


def test_a_failed_setup_still_starts_the_pond(tmp_path, monkeypatch):
    """No camera / nobody there / a failed calibration at the first start used to crash the service
    (which then restarted into the same setup, again and again)."""
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    calls = []

    def broken_setup(args, wait=None, stop=None, service=False):
        assert service
        calls.append(wait)
        raise ImportError("No module named 'picamera2'")
    monkeypatch.setattr(app, "setup", broken_setup)
    # (stop at the display that comes after the setup attempt: the pond itself is tested elsewhere)
    from koipond import display as display_mod
    real = display_mod.Display
    made = []

    class Stop(Exception):
        pass

    def stop_soon(*a, **k):
        made.append(1)
        if len(made) > 1:
            raise Stop()
        return real(*a, **{**k, "headless": True})
    monkeypatch.setattr(display_mod, "Display", stop_soon)
    with pytest.raises(Stop):
        app.run(_run_args())
    assert calls == [setup_mod.WAIT_S]
    ev = [json.loads(line) for f in (tmp_path / "logs").glob("events-*.jsonl") for line in open(f)]
    assert any(e["type"] == "setup" and e["ok"] is False and "picamera2" in e["error"] for e in ev)


def test_no_setup_without_a_camera_or_in_demo(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    monkeypatch.setattr(app, "setup", lambda *a, **k: pytest.fail("setup ran"))
    assert app.run(types.SimpleNamespace(**{**vars(_run_args(no_camera=True)), "frames": 5, "windowed": False})) == 0
    assert app.run(types.SimpleNamespace(**{**vars(_run_args(demo=True)), "frames": 5, "windowed": False})) == 0


def _key(sc):
    return types.SimpleNamespace(type=pygame.KEYDOWN, scancode=sc, unicode="", key=0, mod=0)


def test_setup_keys_need_tab_f1_end_on_their_own():
    from koipond.inputs import Keyboard
    from test_play import SIZE, cfg, new_stats

    kb = Keyboard(SIZE, cfg()["input"], new_stats(), random.Random(1))
    assert kb.handle(_key(43), 10.0) == [] and kb.handle(_key(58), 10.2) == []
    assert kb.handle(_key(77), 10.4) == [("setup",)]
    # a child mashing hits all three, in every order, with other keys in between: never setup
    rng = random.Random(3)
    keys = [43, 58, 77] + list(range(4, 40))
    t, got = 100.0, []
    for _ in range(3000):
        t += 0.05
        sc = rng.choice(keys)
        got += kb.handle(_key(sc), t)
        kb.handle(types.SimpleNamespace(type=pygame.KEYUP, scancode=sc), t + 0.02)
        kb.tick(0.05, t)
    assert ("setup",) not in got
    # Tab, F1, (another key), End: no
    t += 5
    out = kb.handle(_key(43), t) + kb.handle(_key(58), t + .2) + kb.handle(_key(20), t + .3)
    out += kb.handle(_key(77), t + .4)
    assert ("setup",) not in out


# ------------------------------------------------------------------ left click, piano
def test_left_click_moves_on_from_the_piano_but_keeps_floor_test_marks():
    assert "piano" not in app.CLICK_SCENES and "test" in app.CLICK_SCENES


def test_left_clicks_go_all_the_way_round_the_scenes(tmp_path, monkeypatch):
    """Clicking through the scenes stopped at Bubble wrap: the toddler scenes kept left click for play."""
    import time as time_mod

    from koipond.scenes import SCENES
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    real_mono, off = time_mod.monotonic, [0.0]
    monkeypatch.setattr(time_mod, "monotonic", lambda: real_mono() + off[0])
    monkeypatch.setattr(app.SceneManager, "FADE", 0.2)     # (the frames' own clock isn't sped up)
    real = pygame.event.get
    n = [0]

    def fake():
        out = list(real())
        n[0] += 1
        off[0] += 0.5                       # half a second a frame: past the 15-second limit
        if n[0] % 40 == 0:
            out.append(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=(400, 300), button=1))
            out.append(pygame.event.Event(pygame.MOUSEBUTTONUP, pos=(400, 300), button=1))
        return out
    monkeypatch.setattr(pygame.event, "get", fake)
    writes = []
    monkeypatch.setattr(app, "write_scene_file", lambda state, name: writes.append(name))
    args = _run_args(no_camera=True, windowed=False, frames=40 * (len(SCENES) + 1) + 20, scene="koi")
    assert app.run(args) == 0
    assert set(SCENES) <= set(writes) | {"koi"}, f"stuck after {writes[-1] if writes else 'koi'}"


def test_right_click_still_plays_in_the_toddler_scenes(tmp_path, monkeypatch):
    from koipond.scenes.bubblewrap import BubbleWrap
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    played = []
    monkeypatch.setattr(BubbleWrap, "_pop_near", lambda self, x, y, r, cascade=False: played.append((x, y)))
    actions = [("press", 400, 300, 3)]                  # (a right click: a big stomp)
    monkeypatch.setattr(app.Interaction, "tick", lambda *a: actions)
    assert app.run(_run_args(no_camera=True, frames=1, scene="bubblewrap")) == 0
    assert played == [(400, 300)]


def test_left_click_in_piano_during_cooldown_does_not_play_a_note(tmp_path, monkeypatch):
    from koipond.scenes.piano import Piano
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    played = []
    monkeypatch.setattr(Piano, "poke", lambda self, x, y: played.append((x, y)))
    actions = [("scene", "piano"), ("press", 200, 300, 1), ("press", 400, 300, 3)]
    monkeypatch.setattr(app.Interaction, "tick", lambda *a: actions)
    assert app.run(_run_args(no_camera=True, frames=1)) == 0
    assert played == [(400, 300)]


def test_in_the_piano_left_click_changes_scene_and_right_click_plays(tmp_path, monkeypatch):
    """Left click in the piano played a key instead of moving on to the next scene."""
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    writes, played = [], []
    monkeypatch.setattr(app, "write_scene_file", lambda state, name: writes.append(name))
    from koipond.scenes.piano import Piano
    real_poke = Piano.poke
    monkeypatch.setattr(Piano, "poke", lambda self, x, y: (played.append((x, y)), real_poke(self, x, y)))
    real = pygame.event.get
    n = [0]

    def fake():
        out = list(real())
        n[0] += 1
        if n[0] == 10:      # a right click plays the key under it
            out.append(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=(100, 300), button=3))
            out.append(pygame.event.Event(pygame.MOUSEBUTTONUP, pos=(100, 300), button=3))
        if n[0] == 20:      # a left click moves on
            out.append(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=(400, 300), button=1))
            out.append(pygame.event.Event(pygame.MOUSEBUTTONUP, pos=(400, 300), button=1))
        return out
    monkeypatch.setattr(pygame.event, "get", fake)
    args = _run_args(no_camera=True, demo=True, windowed=False, frames=40, scene="piano")
    assert app.run(args) == 0
    assert len(played) == 1, "only the right click plays"
    assert writes and writes[-1] != "piano", "left click moved on to the next scene"


def test_piano_plays_when_someone_steps_on_a_key_once_not_on_jitter():
    from koipond.people import POINTER
    from koipond.scenes.piano import Piano
    from koipond.tracker import Person

    p = Piano((960, 540), load("/nonexistent"), seed=1)
    kid = Person(1, 960 * 2.5 / 8, 300, 40, 0)          # on key 2
    for i in range(20):                                   # standing still: one note
        p.update(1 / 30, [kid], i / 30)
    assert p.counters.get("notes") == 1
    for i in range(20, 60):                               # jitter across the 2|3 line: no more notes
        kid.x = 960 * 3 / 8 + (-3 if i % 2 else 3)
        p.update(1 / 30, [kid], i / 30)
    assert p.counters["notes"] == 2                       # (key 3, once)
    for i in range(60, 100):                              # walks to key 6: plays 4, 5, 6 on the way
        kid.x = 960 * (3 + (i - 60) / 40 * 3.5) / 8
        p.update(1 / 30, [kid], i / 30)
    assert p.counters["notes"] == 5
    mouse = Person(2, 960 * 0.5 / 8, 300, 20, 0, cls=POINTER)    # the mouse plays by clicking, not by passing
    p.update(1 / 30, [mouse], 5.0)
    assert p.counters["notes"] == 5


# ------------------------------------------------------------------ drawing cost and correctness
def test_tint_matches_a_multiply_fill_and_skips_white():
    pygame.display.init()
    pygame.display.set_mode((8, 8))
    a = pygame.Surface((320, 180)).convert()
    for x in range(0, 320, 16):
        a.fill((x % 256, (x * 3) % 256, 200), (x, 0, 16, 180))
    b = a.copy()
    tint = app.Tint()
    tint.apply(a, (250.4, 230, 191))
    b.fill((250, 230, 191), special_flags=pygame.BLEND_RGB_MULT)
    assert pygame.image.tobytes(a, "RGB") == pygame.image.tobytes(b, "RGB")
    before = pygame.image.tobytes(a, "RGB")
    tint.apply(a, (255, 255, 255))
    tint.apply(a, (255.2, 254.6, 255))
    assert pygame.image.tobytes(a, "RGB") == before


@pytest.mark.parametrize("fraction", [0.03, 0.09, 0.25])
def test_edge_fade_strips_match_the_whole_overlay(fraction):
    pygame.display.init()
    pygame.display.set_mode((8, 8))
    a = pygame.Surface((1280, 720)).convert()
    a.fill((200, 180, 160))
    b = a.copy()
    app.apply_edge_fade(a, fraction)
    b.blit(app._EDGE_CACHE[((1280, 720), round(fraction, 3))], (0, 0))
    assert pygame.image.tobytes(a, "RGB") == pygame.image.tobytes(b, "RGB")


def test_bold_text_keeps_the_layout_size():
    from koipond import ui
    pygame.font.init()
    msg = "1-7  koi bubbles race trains bowling space piano"
    w0, h0 = ui.font(34).size(msg)
    w1, h1 = ui.font(34, bold=True).size(msg)
    assert abs(w1 - w0) / w0 < 0.15 and abs(h1 - h0) <= 6


# ------------------------------------------------------------------ camera: photometric dimming
def test_photometric_dimming_is_measured_in_ai_mode(monkeypatch):
    from test_camera_mock import FakeRequest, install_fakes
    install_fakes(monkeypatch)
    monkeypatch.setattr(FakeRequest, "make_array", lambda self, s: np.full((720, 640), 220, np.uint8))
    from koipond.camera import CameraWorker
    from koipond.geometry import Mapper
    from koipond.tracker import SharedDetections

    cfg = load("/nonexistent")
    # the app hands the display setting to the camera with its own settings
    cc = dict(cfg["camera"], photometric_compensation=True)
    shared = SharedDetections()
    w = CameraWorker(cc, Mapper((640, 480), (960, 540)), shared, dcfg=cfg["datalog"])
    w.start()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and shared.photometric == 1.0:
        time.sleep(0.02)
    w.stop()
    w.join(2)
    assert 0.85 <= shared.photometric < 1.0


def test_the_app_passes_photometric_to_the_camera():
    src = (REPO / "koipond" / "app.py").read_text()
    assert 'photometric_compensation=bool(dc.get("photometric_compensation"))' in src


# ------------------------------------------------------------------ calibration backups
def test_a_failed_backup_doesnt_lose_a_new_calibration(tmp_path, monkeypatch):
    from koipond.geometry import Mapper
    path = tmp_path / "calibration.json"
    Mapper((640, 480), (960, 540), np.eye(3)).save(path)

    def no_links(*a):
        raise OSError("Operation not permitted")
    monkeypatch.setattr(os, "link", no_links)
    Mapper((640, 480), (960, 540), np.diag([2.0, 2.0, 1.0])).save(path)
    assert json.loads(path.read_text())["homography"][0][0] == 2.0


# ------------------------------------------------------------------ pond: sound-summoned koi
def test_extra_koi_are_dressed_for_the_floor():
    from koipond.pond import Pond
    cfg = load("/nonexistent")          # carpet: rims and brighter koi
    pond = Pond((960, 540), cfg, seed=2)
    pond.level = 1.0
    for i in range(10):
        pond.update(1 / 30, [], i / 30)
    extra = pond.fish[pond.base_count:]
    assert extra and all(f.rim == pond.fish[0].rim > 0 and f.brightness == pond.fish[0].brightness for f in extra)


# ------------------------------------------------------------------ koi-pond ssh
def test_koi_pond_ssh_quotes_every_word(tmp_path):
    fake = tmp_path / "ssh"
    fake.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n')
    fake.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}")
    out = subprocess.run(["bash", str(REPO / "bin" / "koi-pond"), "ssh", "pi@pond.local", "status", "; touch /tmp/x"],
                         capture_output=True, text=True, env=env)
    assert out.returncode == 0
    args = out.stdout.splitlines()
    assert args[-2:] == ["pi@pond.local", "koi-pond status \\;\\ touch\\ /tmp/x"] and "--" in args
    bad = subprocess.run(["bash", str(REPO / "bin" / "koi-pond"), "ssh", "-oProxyCommand=sh", "status"],
                         capture_output=True, text=True, env=env)
    assert bad.returncode == 2 and "Not a host name" in bad.stdout


# ------------------------------------------------------------------ GPU auto cycle
def test_auto_cycle_waits_after_a_failure(tmp_path, monkeypatch):
    sys.path.insert(0, str(REPO / "tools" / "gpu"))
    import auto

    monkeypatch.setattr(auto.analyze, "camera_pictures", lambda logs: [({"t": 1}, tmp_path / "camera-1.jpg")])
    monkeypatch.setattr(auto.analyze, "dark_at", lambda times, events: [False])
    monkeypatch.setattr(auto.analyze, "read_events", lambda logs: [])
    runs = []

    def failing(cmd, check):
        runs.append(cmd)
        raise subprocess.CalledProcessError(1, cmd)
    monkeypatch.setattr(auto.subprocess, "run", failing)
    with pytest.raises(subprocess.CalledProcessError):
        auto.cycle(tmp_path)
    with pytest.raises(subprocess.CalledProcessError):
        auto.cycle(tmp_path)          # a minute later: tried again (it might have been a one-off)
    auto.cycle(tmp_path)              # twice in a row: not again for a while
    auto.cycle(tmp_path)
    assert len(runs) == 2
    state = json.loads((tmp_path / "auto.json").read_text())
    state["failed"]["analyze.py"]["at"] -= auto.RETRY_AFTER_S + 1
    (tmp_path / "auto.json").write_text(json.dumps(state))
    with pytest.raises(subprocess.CalledProcessError):
        auto.cycle(tmp_path)          # half an hour later: tries again
    assert len(runs) == 3
    (tmp_path / "auto.json").write_text("{not json")
    with pytest.raises(subprocess.CalledProcessError):
        auto.cycle(tmp_path)          # a damaged state file starts afresh instead of crashing


# ------------------------------------------------------------------ second review (v2.6.1)
def test_camera_process_survives_the_scene_and_snapshot_signals(tmp_path, monkeypatch):
    """`systemctl kill` signals every process in the service by default: SIGUSR1/SIGUSR2 used to
    end the camera process (their default action)."""
    import signal
    from test_pi4 import FAKES, wait_until
    from koipond import datalog
    from koipond.camera import CameraProcess
    from koipond.geometry import Mapper
    from koipond.tracker import SharedDetections

    monkeypatch.syspath_prepend(FAKES)
    for m in [m for m in sys.modules if m.startswith("picamera2")]:
        monkeypatch.delitem(sys.modules, m)
    cfg = load("/nonexistent")
    dlog = datalog.DataLog(cfg["datalog"], tmp_path)
    shared = SharedDetections()
    cam = CameraProcess(cfg["camera"], Mapper((640, 480), (960, 540)), shared, dlog=dlog, dcfg=cfg["datalog"])
    cam.start()
    try:
        assert wait_until(lambda: shared.snapshot()[1] > 0)
        pid = cam.proc.pid
        os.kill(pid, signal.SIGUSR2)
        os.kill(pid, signal.SIGUSR1)
        time.sleep(1.0)
        assert cam.proc.pid == pid and cam.proc.is_alive()
    finally:
        cam.stop()
        cam.join(5)
        dlog.close()


def test_cli_signals_only_the_main_process():
    src = (REPO / "bin" / "koi-pond").read_text()
    assert "--kill-whom=main" in src and "--kill-who=main" in src
    plain = [ln for ln in src.splitlines() if "systemctl kill" in ln and "kill-who" not in ln
             and not ln.lstrip().startswith("#")]
    assert not plain, plain


def test_keepalive_feeds_the_watchdog_but_not_for_ever():
    sent = []
    notifier = types.SimpleNamespace(send=lambda *lines: sent.append(lines))
    with app.KeepAlive(notifier, "guided setup", limit_s=0.35, every=0.05):
        time.sleep(0.8)        # a blocking camera start-up that outlasts the limit
    n = len(sent)
    assert 4 <= n <= 10 and sent[0][0] == "WATCHDOG=1"
    time.sleep(0.2)
    assert len(sent) == n      # stopped at the limit: a real hang still trips the watchdog


def test_setup_passed_by_doesnt_come_back_at_every_restart(tmp_path):
    assert setup_mod.due(tmp_path)
    with pytest.raises(setup_mod.Skipped):
        setup_mod.run(_Display(), None, tmp_path, None, app.text, wait=0.1)
    assert not setup_mod.due(tmp_path)          # passed by once: the next restart starts the pond
    setup_mod.request(tmp_path)
    assert setup_mod.due(tmp_path)              # Tab, F1, End still brings it back


def test_setup_that_failed_after_a_key_isnt_offered_again(tmp_path, monkeypatch):
    monkeypatch.setattr(pygame.event, "get", lambda: [types.SimpleNamespace(type=pygame.KEYDOWN)])

    class Cal:
        @staticmethod
        def run(*a, **k):
            raise RuntimeError("Saw 3 dots")
    with pytest.raises(RuntimeError):
        setup_mod.run(_Display(), None, tmp_path, Cal, app.text, focus=False, wait=5)
    assert not setup_mod.due(tmp_path)
    # ...but stopping the service midway isn't a "no thanks"
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(setup_mod.Skipped):
        setup_mod.run(_Display(), None, other, None, app.text, wait=5, stop=lambda: True)
    assert setup_mod.due(other)


def test_training_waits_while_the_analysis_waits_out_its_failures(tmp_path, monkeypatch):
    sys.path.insert(0, str(REPO / "tools" / "gpu"))
    import auto

    pics = [({"t": i}, tmp_path / f"camera-{i}.jpg") for i in range(210)]
    monkeypatch.setattr(auto.analyze, "camera_pictures", lambda logs: pics)
    monkeypatch.setattr(auto.analyze, "dark_at", lambda times, events: [False] * len(times))
    monkeypatch.setattr(auto.analyze, "read_events", lambda logs: [])
    runs = []

    def analysis_fails(cmd, check):
        runs.append(Path(cmd[1]).name)
        if Path(cmd[1]).name == "analyze.py":
            raise subprocess.CalledProcessError(1, cmd)
    with monkeypatch.context() as m:
        m.setattr(auto.subprocess, "run", analysis_fails)
        for _ in range(2):
            with pytest.raises(subprocess.CalledProcessError):
                auto.cycle(tmp_path)
        auto.cycle(tmp_path)        # the third check: analysis waiting, and training must wait too
    assert runs == ["analyze.py", "analyze.py"]
    from koipond.diagnostics import gpu_health
    monkeypatch.setenv("PATH", str(tmp_path))
    assert gpu_health(tmp_path)["last_outcome"] == {"analysis": "retry_delayed", "training": "waiting_for_analysis"}


@pytest.mark.parametrize("history", [None, [dict(file="bad")], "broken"])
def test_gpu_bad_training_history_is_repaired_without_repeating_analysis(tmp_path, monkeypatch, history):
    sys.path.insert(0, str(REPO / "tools" / "gpu"))
    import auto

    names = [f"camera-{i:03}.jpg" for i in range(210)]
    pics = [({"t": i}, tmp_path / name) for i, name in enumerate(names)]
    monkeypatch.setattr(auto.analyze, "camera_pictures", lambda logs: pics)
    monkeypatch.setattr(auto.analyze, "dark_at", lambda times, events: [False] * len(times))
    monkeypatch.setattr(auto.analyze, "read_events", lambda logs: [])
    state = tmp_path / "auto.json"
    state.write_text(json.dumps({"analyze.py": names, "train.py": history,
                                 "failed": {"train.py": {"times": 1, "at": time.time()}}}))
    calls = []

    def insufficient_labels(cmd, check):
        calls.append(Path(cmd[1]).name)
        raise subprocess.CalledProcessError(3, cmd)

    monkeypatch.setattr(auto.subprocess, "run", insufficient_labels)
    auto.cycle(tmp_path)
    auto.cycle(tmp_path)
    assert calls == ["train.py"]
    saved = json.loads(state.read_text())
    assert saved["waiting_for_labels"] == names
    assert "train.py" not in saved and "train.py" not in saved["failed"]


def test_only_people_on_the_keys_play_the_piano():
    from koipond.camera import ADULT, KID
    from koipond.scenes.piano import Piano
    from koipond.tracker import Person

    p = Piano((960, 540), load("/nonexistent"), seed=1)
    ball = Person(1, 960 * 1.5 / 8, 300, 20, 0, cls=36)
    cat = Person(2, 960 * 2.5 / 8, 300, 30, 0, cls=16)
    beyond = Person(3, 960 * 3.5 / 8, -40, 40, 0)           # past the top edge of the projection
    below = Person(4, 960 * 4.5 / 8, 560, 40, 0)            # past the bottom edge
    for i in range(10):
        p.update(1 / 30, [ball, cat, beyond, below], i / 30)
    assert p.counters.get("notes", 0) == 0
    p.update(1 / 30, [Person(5, 960 * 5.5 / 8, 300, 40, 0, cls=KID),
                      Person(6, 960 * 6.5 / 8, 300, 40, 0, cls=ADULT)], 1.0)
    assert p.counters["notes"] == 2
    p.hands = [(960 * 0.5 / 8, 600)]                          # a hand off the projection: no
    p.update(1 / 30, [], 2.0)
    assert p.counters["notes"] == 2


def test_the_app_acknowledges_scene_requests(tmp_path):
    app.write_scene_ack(tmp_path, "space", True)
    assert (tmp_path / app.SCENE_ACK).read_text() == "space ok\n"
    app.write_scene_ack(tmp_path, "piano", False)
    assert (tmp_path / app.SCENE_ACK).read_text() == "piano refused\n"


def _cli(tmp_path, answer):
    """bin/koi-pond with its state folder in tmp_path, and a pretend systemd whose "pond" answers
    a scene request with `answer` (ok / refused / nothing)."""
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    src = (REPO / "bin" / "koi-pond").read_text().replace("STATE=/var/lib/koi-pond", f"STATE={state}")
    cli = tmp_path / "koi-pond"
    cli.write_text(src)
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    reply = {"ok": 'echo "$(cat $S/scene) ok" > $S/scene-ack',
             "refused": 'echo "$(cat $S/scene) refused" > $S/scene-ack', "none": ":"}[answer]
    (bindir / "systemctl").write_text(f"""#!/bin/bash
S={state}
case "$1" in
  is-active) exit 0 ;;
  show) echo "$(id -un)" ;;
  kill) ( sleep 0.3; {reply} ) & ;;
esac
""")
    (bindir / "sudo").write_text('#!/bin/bash\nwhile [[ "$1" == -* ]]; do [[ "$1" == -u ]] && shift; shift; done\nexec "$@"\n')
    for f in ("systemctl", "sudo"):
        (bindir / f).chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    return subprocess.run(["bash", str(cli), "scene", "space"], capture_output=True, text=True, env=env, timeout=20)


@pytest.mark.parametrize("answer, code, says", [("ok", 0, "Switched to: space"),
                                                ("refused", 1, "Not switched"),
                                                ("none", 0, "hasn't confirmed")])
def test_koi_pond_scene_reports_what_the_pond_did(tmp_path, answer, code, says):
    out = _cli(tmp_path, answer)
    assert out.returncode == code and says in out.stdout, (out.stdout, out.stderr)


def test_photometric_sampling_doesnt_take_every_frame_while_inference_is_missing(monkeypatch):
    from test_camera_mock import FakeIMX500, FakePicamera2, install_fakes
    install_fakes(monkeypatch)
    monkeypatch.setattr(FakeIMX500, "get_outputs", lambda self, md, add_batch=False: None)
    grabs = []
    real = FakePicamera2.capture_request
    monkeypatch.setattr(FakePicamera2, "capture_request", lambda self: grabs.append(1) or real(self))
    from koipond.camera import CameraWorker
    from koipond.geometry import Mapper
    from koipond.tracker import SharedDetections

    cfg = load("/nonexistent")
    shared = SharedDetections()
    w = CameraWorker(dict(cfg["camera"], photometric_compensation=True), Mapper((640, 480), (960, 540)),
                     shared, dcfg=cfg["datalog"])
    w.start()
    time.sleep(1.0)
    w.stop()
    w.join(2)
    assert shared.counters["frames"] > 20      # plenty of frames, none with inference results...
    assert len(grabs) == 1                     # ...and one picture for the brightness, not one each
