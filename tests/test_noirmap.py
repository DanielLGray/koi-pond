"""The NoIR maps itself (koipond/noirmap.py): from a child the AI Camera sees on their own, or from
the walk's targets; used instead of the helper's own map when it has none or it stopped lining up;
kept through restarts and keystone moves."""
import json
import math
import random
import sys
import types
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from koipond import fusion as fu  # noqa: E402
from koipond.camera import BODY  # noqa: E402
from koipond.geometry import apply, find_homography  # noqa: E402
from koipond.noirmap import NoirMaps, zone  # noqa: E402
from koipond.tracker import Person  # noqa: E402

SIZE = (960, 540)
W, H = SIZE
# A NoIR low at the floor's bottom edge, looking up it: the floor's corners in its picture (fractions)
CORNERS_CAM = [(250 / 640, 250 / 480), (390 / 640, 250 / 480), (630 / 640, 470 / 480), (10 / 640, 470 / 480)]
FLOOR = [(0, 0), (W, 0), (W, H), (0, H)]
TO_CAM = find_homography(FLOOR, CORNERS_CAM)          # floor (pond px) -> its picture (fractions)
TO_FLOOR = find_homography([(1000 * x, 1000 * y) for x, y in CORNERS_CAM], FLOOR)   # the true map


def seen(x, y):
    """Where the NoIR sees a foot at (x, y) on the floor: (column, row) as fractions."""
    return apply(TO_CAM, x, y)


def cam_frame(people, row=0.9, legs_apart=10.0, noise=0.0, rng=None):
    """A helper's raw positions for people standing at these floor points."""
    legs = []
    for x, y in people:
        for dx in (-legs_apart / 2, legs_apart / 2):
            c, r = seen(x + dx, y)
            if rng:
                c, r = c + rng.gauss(0, noise), r + rng.gauss(0, noise)
            legs.append([round(min(1, max(0, c)), 4), round(min(1, max(0, r)), 4)])
    return {"row": row, "to": 1, "legs": legs, "touch": []}


def person(x, y, cls=0):
    p = Person(1, x, y, 20.0, 0.0, cls=cls)
    return p


def wander(rng):
    """Somewhere in the NoIR's view: the near half of the floor."""
    return rng.uniform(0.15 * W, 0.85 * W), rng.uniform(0.55 * H, 0.95 * H)


def teach(maps, rng, n=200, ai_off=12.0, src="noir"):
    t = 100.0
    made = []
    for _ in range(n):
        t += 0.6
        x, y = wander(rng)
        maps.raw(src, t, cam_frame([(x, y)], noise=0.002, rng=rng))
        ai = person(x + rng.gauss(0, ai_off), y + rng.gauss(0, ai_off))
        made += maps.learn([ai], t, BODY)
    return made


def test_it_learns_where_the_floor_is_from_a_child_the_ai_camera_sees(tmp_path):
    maps = NoirMaps(SIZE, tmp_path)
    made = teach(maps, random.Random(1))
    assert made and made[0] == "noir"
    Hm = maps.map_for("noir", helper_mapped=False)
    assert Hm is not None
    # A foot seen in its picture lands near where it really is
    rng = random.Random(2)
    errs = []
    for _ in range(100):
        x, y = wander(rng)
        c, r = seen(x, y)
        errs.append(math.dist(apply(Hm, 1000 * c, 1000 * r), (x, y)))
    assert np.median(errs) < 15, np.median(errs)
    saved = json.loads((tmp_path / "noir-noir.json").read_text())
    assert saved["how"] == "people" and saved["instead"] is False
    assert maps.health()["noir"]["map"] == "pond"


def test_its_lines_of_sight_go_through_the_child():
    maps = NoirMaps(SIZE)
    teach(maps, random.Random(3))
    Hm = maps.map_for("noir", helper_mapped=False)
    rng = random.Random(4)
    sides = []
    for _ in range(50):
        x, y = wander(rng)
        c, r = seen(x, y)
        ray = maps.sight(Hm, c, 0.9, 1)
        sides.append(abs(fu.offset(x, y, ray)[0]))
        if r > 0.9 + 0.01:                            # (nearer the camera than its touch line: on its side)
            assert fu.offset(x, y, ray)[1] > -15
    assert np.median(sides) < 8


def test_two_children_or_spread_legs_teach_nothing():
    maps = NoirMaps(SIZE)
    maps.raw("noir", 10.0, cam_frame([(300, 400), (600, 420)]))
    assert maps.learn([person(300, 400)], 10.0, BODY) == []
    assert maps.learn([person(300, 400), person(600, 420)], 10.0, BODY) == []
    maps.raw("noir", 11.0, {"row": 0.9, "to": 1, "legs": [[0.4, -1]], "touch": []})    # (feet out of sight)
    assert maps.learn([person(300, 400)], 11.0, BODY) == []
    assert maps.learn([person(300, 400, cls=16)], 11.0, BODY) == []                      # (a cat)
    assert maps.learn([person(300, 400)], 30.0, BODY) == []                               # (no frame then)
    assert not maps.fit("noir").pairs


def test_bad_raw_positions_are_refused():
    maps = NoirMaps(SIZE)
    for cam in ({"row": 2, "to": 1}, {"row": 0.9, "to": 3}, {"row": 0.9, "to": 1, "legs": [[5, 0.5]]},
                {"row": 0.9, "to": 1, "legs": [["x", 1]]}, {"row": 0.9, "to": 1, "touch": [-1]}):
        with pytest.raises((ValueError, TypeError, IndexError, KeyError)):
            maps.raw("noir", 1.0, cam)


def test_which_map_is_used():
    maps = NoirMaps(SIZE)
    assert maps.map_for("noir", False) is None              # nothing learned yet
    f = maps.fit("noir")
    f.H, f.how = np.eye(3), "people"
    assert maps.map_for("noir", False) is not None          # the helper has no map: the pond's
    assert maps.map_for("noir", True) is None               # the helper's own, while it's trusted
    f.how = "walk"
    assert maps.map_for("noir", True) is not None           # an exact one from the walk: the pond's
    f.how = "people"
    assert maps.relearn() == ["noir"]
    assert maps.map_for("noir", True) is None and f.instead  # forgotten; when learned, used instead
    f.H = np.eye(3)
    assert maps.map_for("noir", True) is not None


def test_the_walks_targets_make_an_exact_map(tmp_path):
    maps = NoirMaps(SIZE, tmp_path)
    targets = [(0.2 * W, 0.6 * H), (0.5 * W, 0.6 * H), (0.8 * W, 0.6 * H), (0.8 * W, 0.9 * H),
               (0.5 * W, 0.9 * H), (0.2 * W, 0.9 * H)]
    t = 0.0
    for target in targets:
        for _ in range(4):
            t += 0.3
            maps.raw("noir", t, cam_frame([target]))
            assert maps.walk_pair("noir", t, target)
    assert maps.finish_walk() == {"noir": "mapped"}
    f = maps.fit("noir")
    assert f.how == "walk" and maps.map_for("noir", True) is not None
    c, r = seen(0.4 * W, 0.75 * H)
    assert math.dist(apply(f.H, 1000 * c, 1000 * r), (0.4 * W, 0.75 * H)) < 4
    few = NoirMaps(SIZE)
    few.raw("noir", 1.0, cam_frame([targets[0]]))
    few.walk_pair("noir", 1.0, targets[0])
    assert few.finish_walk() == {"noir": "too few"}
    again = NoirMaps(SIZE, tmp_path)                        # next start: the walk's map is back
    assert again.map_for("noir", True) is not None and again.fit("noir").how == "walk"


def test_a_knocked_noir_is_noticed_and_learned_again():
    """FloorFit's own check: new pairs stop agreeing with the map (it was turned on its mount)."""
    maps = NoirMaps(SIZE)
    rng = random.Random(5)
    teach(maps, rng)
    f = maps.fit("noir")
    assert f.H is not None
    turn = find_homography(CORNERS_CAM, [(x + 0.12, y) for x, y in CORNERS_CAM])  # its view slid sideways
    t = 1000.0
    for _ in range(80):
        t += 0.6
        x, y = wander(rng)
        frame = cam_frame([(x, y)])
        frame["legs"] = [[round(min(1, max(0, apply(turn, c, r)[0])), 4), r] for c, r in frame["legs"]]
        maps.raw("noir", t, frame)
        maps.learn([person(x, y)], t, BODY)
    assert f.H is None or len(f.checks) < 60      # forgotten (and learning again)


def test_the_map_follows_the_keystone(tmp_path):
    maps = NoirMaps(SIZE, tmp_path)
    teach(maps, random.Random(6))
    Hm = np.array(maps.map_for("noir", False))
    M = np.array([[0.9, 0, 48], [0, 0.9, 27], [0, 0, 1.0]])     # the picture pinned in 10%
    maps.reshape(M)
    c, r = seen(480, 400)
    before = apply(Hm, 1000 * c, 1000 * r)
    after = apply(maps.map_for("noir", False), 1000 * c, 1000 * r)
    assert after == pytest.approx(apply(M, *before), abs=1e-6)


def test_zone_is_between_the_edges_of_its_view():
    maps = NoirMaps(SIZE)
    view = maps.view(TO_FLOOR, {"row": 0.9, "to": 1})
    near = apply(TO_FLOOR, 500, 950)                      # (between the touch line and the camera)
    assert zone(view, *near, 20)
    assert not zone(view, -300, 500, 20) and not zone(view, 1300, 500, 20)
    assert not zone(view, 480, 50, 20)                    # far past its touch line


# ------------------------------------------------------------------ the pond's side of the messages
def _reader(monkeypatch, maps, now=100.0):
    from koipond import sensors
    sock = Mock()
    sock.recv.side_effect = [BlockingIOError()]
    monkeypatch.setattr(sensors.socket, "socket", lambda *a: sock)
    monkeypatch.setattr(sensors, "time", types.SimpleNamespace(time=lambda: now))
    r = sensors.Sensors()
    r.noir_maps = maps
    return r


def _send(r, *packets):
    r.sock.recv.side_effect = [json.dumps(p).encode() for p in packets] + [BlockingIOError()]


def test_a_helper_without_a_map_gives_touches_once_the_pond_has_learned_one(monkeypatch):
    maps = NoirMaps(SIZE)
    r = _reader(monkeypatch, maps)
    scene = Mock(w=W, h=H)
    foot = (430.0, 450.0)
    c, _ = seen(*foot)
    frame = cam_frame([foot])
    frame["touch"] = [round(c, 4)]
    _send(r, dict(kind="touch", src="noir", map_id="auto", time=99.9, points=[], cam=frame))
    r.poll(scene, defer=True)
    assert r.actions == [] and r.rays() == []             # nothing to place them by yet
    assert maps.frames["noir"]                             # (but kept, to learn from)
    teach(maps, random.Random(7))
    _send(r, dict(kind="touch", src="noir", map_id="auto", time=99.95, points=[], cam=frame))
    r.poll(scene, defer=True)
    assert len(r.actions) == 1 and r.actions[0].ray is not None
    assert abs(fu.offset(*foot, r.actions[0].ray)[0]) < 10    # its line of sight passes the foot
    assert len(r.rays()) == 2 and "noir" in r.views


def test_a_helpers_own_map_is_used_until_the_pond_knows_better(monkeypatch):
    maps = NoirMaps(SIZE)
    r = _reader(monkeypatch, maps)
    scene = Mock(w=W, h=H)
    teach(maps, random.Random(8))
    frame = cam_frame([(430.0, 450.0)])
    msg = dict(kind="touch", src="noir", map_id="m1", time=99.9, points=[[0.5, 0.7]], near=[[0.5, 0.75]],
               legs=[[[0.5, 0.7], [0.5, 0.75]]], cam=frame, view=[[[0.1, 0.7], [0.1, 0.75]], [[0.9, 0.7], [0.9, 0.75]]])
    _send(r, msg)
    r.poll(scene, defer=True)
    assert r.actions[0] == pytest.approx((480, 378))       # the helper's map (trusted)
    assert r.views["noir"][0][0] == pytest.approx((96, 378))
    maps.fit("noir").instead = True                         # (the two cameras disagreed: the NoIR moved)
    _send(r, dict(msg, time=99.95))
    r.poll(scene, defer=True)
    assert r.rays()[0][0] != pytest.approx((480, 378))      # the pond's own map now
