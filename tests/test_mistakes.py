"""The floor camera catching the AI Camera out: pictures for training, checked against the teacher."""
import json
import math
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
sys.path.insert(0, str(REPO / "tools" / "gpu"))

from koipond import referee as rf  # noqa: E402
from koipond.geometry import Mapper  # noqa: E402
from test_referee import NEAR, PAST, SIDE, UNIT, VIEW, in_view, person  # noqa: E402
from test_fusion import legs_of  # noqa: E402


def look(r, cands, rays, people, lux=400.0, at=1.0, dt=0.25):
    r.observe(at, cands, lux, rays, [VIEW], people, SIDE, PAST, NEAR, UNIT, dt, in_view)


def test_the_referee_notes_the_mistakes_made_at_the_threshold_in_use():
    r = rf.Referee(0.40)
    # Legs the AI Camera scored 0.3 (under 0.40): a miss. Legs it scored 0.5: fine.
    look(r, [(500.0, 400.0, 0, 0.3)], legs_of(500.0, 400.0), [person(1, 500.0, 400.0, vx=200)])
    got = r.take_mistakes()
    assert [k for k, _ in got] == ["miss"] and len(got[0][1]) == 2
    look(r, [(500.0, 400.0, 0, 0.5)], legs_of(500.0, 400.0), [person(1, 500.0, 400.0, vx=200)], at=2.0)
    assert r.take_mistakes() == []
    # Someone counted (0.45), moving in the floor camera's view, no legs there: a phantom
    look(r, [(420.0, 300.0, 0, 0.45)], [], [person(2, 420.0, 300.0, vx=200)], at=3.0)
    assert r.take_mistakes() == [("phantom", (420.0, 300.0))]
    # ...but one the camera didn't count (0.3) is no mistake of the camera's
    look(r, [(420.0, 300.0, 0, 0.3)], [], [person(2, 420.0, 300.0, vx=200)], at=4.0)
    assert r.take_mistakes() == []
    # A coat: counted, standing in view for 20 s, never any legs
    coat = rf.Referee(0.40)
    for i in range(90):
        look(coat, [(420.0, 300.0, 0, 0.42)], [], [person(3, 420.0, 300.0)], at=10.0 + i * 0.25)
    assert ("phantom", (420.0, 300.0)) in coat.take_mistakes()


def test_a_floor_point_maps_back_to_the_camera_pixel_that_sees_it():
    m = Mapper((640, 480), (960, 540), H=[[1.4, 0.1, 5], [0.05, 1.2, 3], [0.0001, 0.0002, 1]], k1=0.08)
    for pt in [(10, 10), (320, 240), (600, 470), (100, 400)]:
        assert m.to_camera(*m.to_pond(*pt)) == pytest.approx(pt, abs=0.01)
    plain = Mapper((640, 480), (960, 540), H=[[1.5, 0, 0], [0, 1.125, 0], [0, 0, 1]])
    assert plain.to_camera(480, 270) == pytest.approx((320, 240))


# ---------------------------------------------------------------------------- on the PC
def test_the_pc_finds_the_evidence_for_each_picture_and_checks_it_against_the_teacher():
    import analyze
    pic = lambda name, ts, reason="mistake": ({"ts": ts, "reason": reason}, Path(name))      # noqa: E731
    events = [{"type": "camera_mistake", "ts": 100.0, "kind": "miss", "cam": [[100, 200], [120, 220], [140, 240]]},
              {"type": "camera_mistake", "ts": 200.0, "kind": "phantom", "cam": [[300, 300]]},
              {"type": "camera_mistake", "ts": 300.0, "kind": "weird", "cam": [[1, 1]]},
              {"type": "camera_mistake", "ts": 400.0, "kind": "miss", "cam": [["x", 1]]}]
    pictures = [pic("a.jpg", 100.2), pic("b.jpg", 200.5), pic("c.jpg", 300.1), pic("d.jpg", 400.1),
                pic("e.jpg", 110.0), pic("f.jpg", 100.3, "visitor")]
    ev = analyze.noir_evidence(events, pictures)
    assert set(ev) == {"a.jpg", "b.jpg"}
    assert ev["a.jpg"]["kind"] == "miss" and ev["b.jpg"]["cam"] == [(300.0, 300.0)]
    person = (110, 150, 170, 260, 0, 0.9)
    assert analyze.noir_agrees(ev["a.jpg"], [person])                 # (the teacher sees the child on the line)
    assert not analyze.noir_agrees(ev["a.jpg"], [(400, 50, 450, 120, 0, 0.9)])
    assert analyze.noir_agrees(ev["b.jpg"], [person])                 # (nobody where the camera saw one)
    assert not analyze.noir_agrees(ev["b.jpg"], [(280, 260, 330, 340, 0, 0.8)])
    assert analyze.noir_agrees(ev["b.jpg"], [(280, 260, 330, 340, 0, 0.3)])   # (an unsure box isn't a person)


def test_training_uses_the_cases_the_teacher_agrees_with_and_leaves_out_the_rest(tmp_path):
    import train
    pictures, cache = [], {}
    for i in range(40):
        p = tmp_path / f"camera-202612{10 + i % 12:02d}-{10 + i % 9:02d}0000-{i:03d}.jpg"
        p.write_bytes(b"jpg")
        pictures.append(({"det": []}, p))
        cache[p.name] = [(100, 100, 160, 220, 0, 0.9)]
    evidence = {pictures[0][1].name: {"kind": "miss", "cam": [(130.0, 150.0)]},          # agrees
                pictures[1][1].name: {"kind": "phantom", "cam": [(130.0, 150.0)]},       # disagrees
                pictures[2][1].name: {"kind": "phantom", "cam": [(500.0, 400.0)]}}       # agrees
    yaml, counts = train.build_dataset(pictures, cache, tmp_path / "ds", evidence=evidence)
    assert counts["left_out_floor_camera_disagrees"] == 1
    names = {f.name for f in (tmp_path / "ds" / "images" / "train").iterdir()}
    trained = [n for n in (pictures[0][1].name, pictures[2][1].name) if n in names]
    for n in trained:
        assert f"noir1-{n}" in names and f"noir2-{n}" in names
    assert counts["floor_camera_examples"] == len(trained)
    assert pictures[1][1].name not in names and not any(pictures[1][1].name in n for n in names)
    assert yaml is not None and json.dumps(counts)


def test_the_running_pond_keeps_a_picture_of_a_mistake_in_a_study(tmp_path, monkeypatch):
    """With a study with pictures on: the floor camera sees legs the AI Camera scored under its
    threshold; the pond logs where (in camera pixels) and asks the camera for a picture."""
    import test_fusion
    from koipond import referee, study
    study.start(tmp_path, 3, True)
    asked = []

    real = referee.Referee.observe

    def observe(self, *a, **k):
        real(self, *a, **k)
        self.mistakes.append(("miss", ((480.0, 300.0), (480.0, 330.0))))
    monkeypatch.setattr(referee.Referee, "observe", observe)
    import koipond.camera as camera
    _, _, _, events, _ = test_fusion._run_pond(tmp_path, monkeypatch, seconds=3.0,
                                               snap=lambda code=1: asked.append(code))
    mistakes = [e for e in events if e.get("type") == "camera_mistake"]
    assert len(mistakes) == 1 and mistakes[0]["kind"] == "miss"       # (one picture per two minutes)
    assert all(len(p) == 2 and all(math.isfinite(v) for v in p) for p in mistakes[0]["cam"])
    assert asked.count(3) == 1                  # (and the study's own picture of the child arriving: 2)
    assert camera.SNAP_REASONS[3] == "mistake"
