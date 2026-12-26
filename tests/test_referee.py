"""The NoIR as referee for the AI Camera's threshold for people (koipond/referee.py)."""
import json
import math
import random
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from koipond import referee as rf  # noqa: E402
from koipond.tracker import Person  # noqa: E402
from test_fusion import CAM, sight, legs_of  # noqa: E402

UNIT = 540.0
SIDE, PAST, NEAR = 54.0, 21.6, 170.0
VIEW = [sight(100.0, 200.0), sight(860.0, 200.0)]


def in_view(x, y):
    return math.dist((x, y), CAM) < 420 and 100 < x < 860


def person(pid, x, y, vx=0.0, cls=0):
    p = Person(pid, x, y, 20.0, 0.0, cls=cls)
    p.vx = vx
    return p


def feed(r, frames, seed=1):
    """frames: [(cands, rays, people, lux)]: one AI Camera picture each, 0.25 s apart."""
    t = 0.0
    for cands, rays, people, lux in frames:
        t += 0.25
        r.observe(t, cands, lux, rays, [VIEW], people, SIDE, PAST, NEAR, UNIT, 0.25, in_view)


def run_minutes(r, minutes, make):
    now = 0.0
    changes = []
    for _ in range(minutes):
        feed(r, [make() for _ in range(240)])
        now += r.EVERY
        changes.append(r.step(now))
    return changes


def test_in_a_dim_room_it_lowers_the_threshold_for_children_it_was_missing():
    """The AI Camera scores children 0.32-0.38 in the dark; nothing that isn't there scores at all."""
    rng = random.Random(1)
    r = rf.Referee(0.40)

    def frame():
        x, y = rng.uniform(300, 650), rng.uniform(320, 480)
        score = rng.choice([0.32, 0.35, 0.379, 0.45])
        return [(x + 5, y, 0, score)], legs_of(x, y), [person(1, x, y, vx=200)], 3.0
    run_minutes(r, 8, frame)
    assert r.threshold(3.0) <= 0.33
    assert r.threshold(500.0) == 0.40                 # (bright: no evidence, left alone)


def test_with_a_coat_on_a_chair_it_raises_the_threshold_above_it():
    """In bright light: children score 0.5-0.6 on their legs; a coat in the NoIR's view scores
    0.42 and the NoIR never sees legs there."""
    rng = random.Random(2)
    r = rf.Referee(0.40)
    coat = (420.0, 300.0)

    def frame():
        x, y = rng.uniform(500, 700), rng.uniform(380, 480)
        return ([(x, y, 0, rng.choice([0.5, 0.562, 0.6])), (coat[0], coat[1], 0, 0.42)], legs_of(x, y),
                [person(1, x, y, vx=200), person(2, *coat)], 400.0)
    run_minutes(r, 6, frame)
    assert r.threshold(400.0) >= 0.43


def test_dogs_legs_are_not_its_business_and_bad_evidence_stays_inside_limits():
    rng = random.Random(3)
    r = rf.Referee(0.40)

    def dog():
        x, y = rng.uniform(300, 650), rng.uniform(320, 480)
        return [(x, y, 17, 0.6), (x, y, 0, 0.05)], legs_of(x, y), [person(1, x, y, vx=200, cls=17)], 400.0
    feed(r, [dog() for _ in range(300)])
    assert len(r.legs["bright"]) == 0

    def nobody_ever():                     # legs everywhere, the AI Camera never sees anyone: no
        x, y = rng.uniform(300, 650), rng.uniform(320, 480)          # threshold would help, so it's left
        return [], legs_of(x, y), [], 400.0
    run_minutes(r, 10, nobody_ever)
    assert r.threshold(400.0) == 0.40

    def faint():                           # children scoring 0.30 at best: down to the limit, no further
        x, y = rng.uniform(300, 650), rng.uniform(320, 480)
        return [(x, y, 0, rng.choice([0.2, 0.3]))], legs_of(x, y), [person(1, x, y, vx=200)], 400.0
    low = rf.Referee(0.40)
    run_minutes(low, 30, faint)
    assert low.threshold(400.0) == rf.Referee.LIMITS[0]


def test_one_step_a_minute_and_only_when_clearly_better():
    rng = random.Random(4)
    r = rf.Referee(0.40)

    def frame():
        x, y = rng.uniform(300, 650), rng.uniform(320, 480)
        return [(x, y, 0, 0.32)], legs_of(x, y), [person(1, x, y, vx=200)], 400.0
    changes = run_minutes(r, 3, frame)
    assert [c.get("bright") for c in changes] == [None, 0.38, 0.36]      # (the first call starts the clock)
    settled = rf.Referee(0.40)

    def fine():
        x, y = rng.uniform(300, 650), rng.uniform(320, 480)
        return [(x, y, 0, 0.6)], legs_of(x, y), [person(1, x, y, vx=200)], 400.0
    assert run_minutes(settled, 3, fine) == [{}, {}, {}]


def test_tuned_thresholds_are_kept_but_not_over_a_new_config(tmp_path, caplog):
    path = tmp_path / "referee.json"
    r = rf.Referee(0.40, path)
    r.tuned["dim"] = 0.34
    r.save()
    assert rf.Referee(0.40, path).threshold(1.0) == 0.34
    assert rf.Referee(0.45, path).threshold(1.0) == 0.45          # (a grown-up changed camera.threshold)
    path.write_text(json.dumps({"base": 0.40, "bright": 0.9, "dim": 0.3}))
    assert rf.Referee(0.40, path).threshold(1.0) == 0.40
    path.write_text("nonsense")
    assert rf.Referee(0.40, path).threshold(1.0) == 0.40
    assert "tuning the camera's thresholds again" in caplog.text


def test_f1():
    assert rf.f1([0.5, 0.5], [], 0.4) == 1.0
    assert rf.f1([0.3], [], 0.4) == 0.0
    assert rf.f1([0.5], [0.45], 0.4) == pytest.approx(2 / 3)
