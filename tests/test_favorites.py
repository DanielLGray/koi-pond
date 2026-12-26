"""What the kids enjoy (favourite scenes) and games pitched at their level."""
import os
import random
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SDL_VIDEODRIVER"] = "dummy"

from koipond import config  # noqa: E402
from koipond.play import Play  # noqa: E402
from koipond.scenes import make_scene  # noqa: E402


def played(p, scene, seconds, share, step=1.0):
    for i in range(int(seconds / step)):
        p.tick(scene, step, 1, (i % 100) < share * 100)


def test_favourites_are_the_most_played_scenes(tmp_path):
    p = Play(tmp_path / "play.json")
    t = 1_700_000_000.0
    played(p, "bubbles", 900, 0.9)
    played(p, "koi", 900, 0.5)
    p.flush(t)
    assert p.favorites() == []                       # (three scenes needed first)
    played(p, "moles", 900, 0.7)
    p.tick("space", 100.0, 0, True)                  # (no children: doesn't count)
    p.flush(t + 60)
    assert p.favorites() == ["bubbles", "moles", "koi"]
    assert p.score("bubbles") > p.score("moles") > p.score("koi") > 0
    assert p.wake_choice("koi", ["koi", "bubbles", "moles"]) == "bubbles"
    assert p.wake_choice("bubbles", ["koi", "bubbles", "moles"]) is None
    assert p.wake_choice("koi", ["koi", "space", "fireflies"]) is None       # (calm mode: no data)
    # Older play counts for less: two weeks on, half as much
    before = p.scenes["bubbles"]["present"]
    p.flush(t + 60 + 14 * 86400)
    assert p.scenes["bubbles"]["present"] == pytest.approx(before / 2, rel=0.01)
    p.save(force=True)
    again = Play(tmp_path / "play.json")
    assert again.favorites() == ["bubbles", "moles", "koi"]
    assert Play(tmp_path / "play.json", {"favorites": False}).wake_choice("koi", ["koi", "bubbles"]) is None


def test_a_rotation_picks_favourites_more_often():
    p = Play()
    order = ["koi", "bubbles", "moles", "trains"]
    rng = random.Random(1)
    assert [p.pick(s, order, rng) for s in order] == ["bubbles", "moles", "trains", "koi"]   # (in order at first)
    played(p, "bubbles", 1200, 0.95)
    played(p, "koi", 1200, 0.3)
    played(p, "moles", 1200, 0.5)
    p.flush(1e9)
    picks = [p.pick("trains", order, rng) for _ in range(600)]
    assert picks.count("bubbles") > picks.count("moles") > picks.count("koi") and "trains" not in picks
    assert p.pick("koi", ["koi"], rng) == "koi"


def test_games_get_easier_for_a_child_who_keeps_missing_and_harder_as_they_improve(tmp_path):
    p = Play(tmp_path / "play.json")
    assert p.counted("moles", {"bonks": 2, "escaped": 8}, 1) is None          # (12 tries first)
    old, new = p.counted("moles", {"bonks": 1, "escaped": 1}, 1)               # 3 of 12
    assert (old, new) == (1.0, 1.15) and p.ease("moles") == 1.15
    for _ in range(20):
        p.counted("moles", {"bonks": 1, "escaped": 11}, 1)
    assert p.ease("moles") == 1.8                                               # (no further than this)
    assert p.counted("moles", {"bonks": 12}, 1) == (1.8, pytest.approx(1.8 / 1.15, abs=1e-3))
    assert p.counted("moles", {"bonks": 12}, 0) is None                        # (no child playing)
    assert p.counted("koi", {"splashes": 12}, 1) is None                       # (not a game)
    # Color pop: every other colour popped is a miss
    for _ in range(3):
        p.counted("colorpop", {"found": 1, "popped": 4}, 1)
    assert p.ease("colorpop") == 1.15
    assert Play(tmp_path / "play.json").ease("moles") == pytest.approx(1.8 / 1.15, abs=1e-3)   # (kept)
    assert Play(tmp_path / "play.json", {"adapt": False}).ease("moles") == 1.0
    lines = Play(tmp_path / "play.json").summary({"moles": "Stomp the moles"})
    assert any("Stomp the moles: easier" in line for line in lines)


@pytest.fixture
def cfg():
    return config.load("/nonexistent.toml")


def test_the_games_follow_the_difficulty(cfg):
    moles = make_scene("moles", (960, 540), cfg, seed=1)
    usual = [moles._up_time() for _ in range(200)]
    moles.ease = 1.5
    easier = [moles._up_time() for _ in range(200)]
    assert min(easier) >= 1.5 * 3.5 - 1e-9 and max(usual) <= 5.0 and sum(easier) > 1.4 * sum(usual)
    moles.audience = "adult"
    assert max(moles._up_time() for _ in range(50)) <= 2.4                   # (grown-ups: their own pace)
    learn = make_scene("learn", (960, 540), cfg, seed=1)
    learn.n = 4
    assert learn.count_now() == 4
    learn.ease = 1.8
    assert learn.count_now() == 2
    learn.ease = 0.7
    assert learn.count_now() == 6
    learn.ease = 1.8
    learn.new_round(0.0)
    assert len(learn.targets) == 2
    pop = make_scene("colorpop", (960, 540), cfg, seed=1)
    pop.ease = 1.8
    pop.balls = []
    for _ in range(12):
        pop._spawn()
    assert sum(1 for b in pop.balls if b.color == pop.want) >= 5


def test_the_pond_wakes_up_to_the_favourite(tmp_path, monkeypatch):
    """Nobody about for a while (it rests), then a child comes: the favourite scene, once."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import test_fusion
    from koipond import app

    monkeypatch.setattr(app, "FAVORITE_AFTER_S", 1.0)
    asked = []

    def wake_choice(self, current, among):
        asked.append((current, "bubbles" in among))
        return "bubbles"
    monkeypatch.setattr(Play, "wake_choice", wake_choice)
    _, _, _, events, _ = test_fusion._run_pond(tmp_path, monkeypatch, seconds=6.0, rest="after_minutes = 0.02\n",
                                               present=lambda t: t > 3.5)
    rests = [(e["previous"], e["state"]) for e in events if e.get("type") == "rest"]
    assert ("awake", "resting") in rests and ("resting", "awake") in rests
    assert asked == [("koi", True)]
    assert [e["scene"] for e in events if e.get("type") == "favorite"] == ["bubbles"]
    assert (tmp_path / "scene").read_text().strip() == "bubbles"
