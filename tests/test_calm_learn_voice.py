"""Calm mode, the "find it" learning game and its voice."""
import os
import sys
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame  # noqa: E402

from koipond import config, voice  # noqa: E402
from koipond.calm import Calm  # noqa: E402
from koipond.scenes import SCENES, make_scene  # noqa: E402
from koipond.scenes.learn import Learn, prompt  # noqa: E402


# ----------------------------------------------------------------------------- calm mode
def _wall(h, m):
    lt = time.localtime()
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, m, 0, 0, 0, -1))


def test_calm_hours_and_by_hand(tmp_path):
    c = Calm({"enabled": False, "hours": "6pm-7pm"}, tmp_path)
    assert c.active(wall=_wall(18, 30)) and not c.active(wall=_wall(17, 59))
    c.set("on")
    assert c.active(wall=_wall(9, 0)) and c.describe() == "on (by hand)"
    assert Calm({"enabled": False, "hours": ""}, tmp_path).override is True, "kept across a restart"
    c.set("off")
    assert not c.active(wall=_wall(18, 30))
    c.set("auto")
    assert c.active(wall=_wall(18, 30)) and (tmp_path / "calm").read_text().strip() == "auto"
    assert Calm({"enabled": True, "hours": ""}, None).active(wall=_wall(3, 0))


def test_calm_settings_are_checked(tmp_path, caplog):
    p = tmp_path / "c.toml"
    p.write_text('[calm]\nscenes = ["koi", "nonsense"]\nhours = "teatime"\nspeed = 5\n[learn]\ntopics = ["dinosaurs"]\n'
                 '[glare]\nprojector_at = [1, 2, 3]\n[lidar]\nfloor = [[1, 2]]\n')
    cfg = config.load(str(p))
    assert cfg["calm"]["scenes"] == ["koi"] and cfg["calm"]["hours"] == "" and cfg["calm"]["speed"] == 1.0
    assert cfg["learn"]["topics"] == config.DEFAULTS["learn"]["topics"]
    assert cfg["glare"]["projector_at"] == [] and cfg["lidar"]["floor"] == []


def test_the_scene_manager_keeps_to_the_calm_scenes(tmp_path):
    from koipond import app
    cfg = config.load("/nonexistent")
    dlog = types.SimpleNamespace(event=lambda *a, **k: None)
    sm = app.SceneManager((480, 270), cfg, 1, dlog, "koi")
    sm.calm = ["koi", "bubbles"]
    assert sm.next("input") and sm.scene.name == "bubbles"
    sm.unlock = 0
    assert sm.next("input") and sm.scene.name == "koi"
    sm.unlock = 0
    assert not sm.switch("race", "input"), "a lively scene isn't picked up in calm mode..."
    assert sm.switch("race", "request"), "...unless a grown-up asks for it by name"
    sm.unlock = time.monotonic() + 10
    assert sm.switch("koi", "calm", force=True), "a grown-up's choice isn't held up by the 15 s limit"


# ----------------------------------------------------------------------------- the learning game
class FakeVoice:
    def __init__(self):
        self.said = []

    def say(self, text, interrupt=True):
        self.said.append(text)

    def prepare(self, texts):
        pass

    def busy(self):
        return False


@pytest.fixture
def heard(monkeypatch):
    v = FakeVoice()
    monkeypatch.setattr(voice, "_active", v)
    return v.said


def kid(pid, x, y):
    return types.SimpleNamespace(pid=pid, x=x, y=y, cls=0, vx=0.0, vy=0.0, r=20, still_since=0.0)


def _game(topics=("shapes",), n=4):
    cfg = config.load("/nonexistent")
    cfg["learn"]["topics"] = list(topics)
    cfg["learn"]["targets"] = n
    return Learn((960, 540), cfg, seed=3)


def test_it_asks_only_when_someone_is_there(heard):
    g = _game()
    g.update(0.03, [], 0.0)
    assert g.targets and g.answer is not None and heard == [], "an empty room stays quiet"
    g.update(0.03, [kid(1, 5, 5)], 1.0)
    assert heard and heard[-1] == prompt("shapes", g.targets[g.answer].item)


def test_standing_on_the_answer_finds_it(heard):
    g = _game()
    t = 0.0
    g.update(0.03, [kid(1, 5, 5)], t)
    ans = g.targets[g.answer]
    for _ in range(20):                                      # standing on it for a moment
        t += 0.05
        g.update(0.05, [kid(1, ans.x, ans.y)], t)
    assert g.found == 1 and g.answer is None
    assert any(s.startswith("Yes!") and ans.item in s for s in heard)
    for _ in range(80):                                      # and a new round starts
        t += 0.05
        g.update(0.05, [kid(1, 5, 5)], t)
    assert g.answer is not None and g.targets[g.answer] is not ans


def test_passing_over_a_target_doesnt_count(heard):
    g = _game()
    g.update(0.03, [kid(1, 5, 5)], 0.0)
    ans = g.targets[g.answer]
    g.update(0.03, [kid(1, ans.x, ans.y)], 0.1)
    g.update(0.03, [kid(1, 5, 5)], 0.2)
    assert g.found == 0


def test_another_one_says_what_it_is_and_asks_again(heard):
    g = _game()
    g.update(0.03, [kid(1, 5, 5)], 0.0)
    other = next(i for i in range(len(g.targets)) if i != g.answer)
    t = 0.0
    for _ in range(20):
        t += 0.05
        g.update(0.05, [kid(1, g.targets[other].x, g.targets[other].y)], t)
    assert g.found == 0 and g.answer is not None
    assert heard[-1].startswith("That's") and prompt("shapes", g.targets[g.answer].item) in heard[-1]
    assert g.counters.get("other") == 1, "said once, not every frame"


def test_clicks_count_and_every_topic_draws(heard):
    surf = pygame.Surface((960, 540))
    for topic in ("colors", "shapes", "letters", "numbers"):
        g = _game((topic,), n=6)
        g.update(0.03, [], 0.0)
        g.press(g.targets[g.answer].x, g.targets[g.answer].y, 1)
        assert g.found == 1
        g.draw(surf)
    assert "learn" in SCENES and make_scene("learn", (480, 270), config.load("/nonexistent")).name == "learn"


# ----------------------------------------------------------------------------- the voice
def test_phrases_are_made_once_and_kept(tmp_path):
    made = []

    def fake_espeak(cmd, **kw):
        made.append(cmd[-1])
        out = cmd[cmd.index("-w") + 1]
        import wave
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(22050)
            w.writeframes(b"\0\0" * 2205)

    v = voice.Voice(tmp_path / "v", run=fake_espeak, which=lambda n: "/usr/bin/espeak-ng")
    try:
        assert v.enabled
        v.say("Find the star!")
        end = time.monotonic() + 3
        while not v.path("Find the star!").exists() and time.monotonic() < end:
            time.sleep(0.02)
        assert v.path("Find the star!").exists()
        v.tick()
        v.prepare(["Find the star!", "Find red!"])
        end = time.monotonic() + 3
        while not v.path("Find red!").exists() and time.monotonic() < end:
            time.sleep(0.02)
        assert made.count("Find the star!") == 1, "made once, then kept"
    finally:
        v.close()


def test_no_espeak_no_voice(tmp_path):
    v = voice.Voice(tmp_path / "v", which=lambda n: None)
    assert not v.enabled and v.say("hello") is False


def test_the_phrase_cache_is_trimmed_at_start(tmp_path, monkeypatch):
    folder = tmp_path / "v"
    folder.mkdir()
    for n in range(12):
        p = folder / f"{n:016x}.wav"
        p.write_bytes(b"x")
        os.utime(p, (1000 + n, 1000 + n))
    monkeypatch.setattr(voice.Voice, "KEEP", 5)
    v = voice.Voice(folder, run=lambda *a, **k: None, which=lambda n: "/usr/bin/espeak-ng")
    try:
        end = time.monotonic() + 3
        while len(list(folder.glob("*.wav"))) > 5 and time.monotonic() < end:
            time.sleep(0.02)
        left = sorted(p.name for p in folder.glob("*.wav"))
        assert left == [f"{n:016x}.wav" for n in range(7, 12)]     # the newest kept
    finally:
        v.close()


def test_the_phrase_cache_is_trimmed_while_running(tmp_path, monkeypatch):
    """A pond left on for weeks: the cache is kept to KEEP phrases as it goes, not only at a start."""
    folder = tmp_path / "v"

    def fake_espeak(cmd, **k):
        Path(cmd[cmd.index("-w") + 1]).write_bytes(b"RIFF")
    monkeypatch.setattr(voice.Voice, "KEEP", 30)
    v = voice.Voice(folder, run=fake_espeak, which=lambda n: "/usr/bin/espeak-ng")
    try:
        v.prepare([f"Find the number {n}!" for n in range(250)])
        end = time.monotonic() + 10
        while v.made < 250 and time.monotonic() < end:
            time.sleep(0.02)
        assert v.made == 250
        assert len(list(folder.glob("*.wav"))) <= 30 + 50     # (trimmed every 100 made)
    finally:
        v.close()
