"""The AI Camera and a low floor camera (the NoIR) together (koipond/fusion.py): the low camera's
lines of sight put the AI Camera's people exactly sideways, touches land under the foot, and
someone the AI Camera loses in the dark stays while their legs are still seen."""
import json
import math
import random
import sys
import types
from pathlib import Path
from unittest.mock import Mock

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from koipond import fusion as fu  # noqa: E402
from koipond.camera import BODY  # noqa: E402
from koipond.tracker import Person, PeopleTracker  # noqa: E402

SIZE = (960, 540)
CAM = (480.0, 600.0)        # the low camera: below the floor's bottom edge, looking up across it
LINE = 420.0                # its touch line: this far out from it


def sight(x, y):
    """The low camera's line of sight through (x, y): P on its touch line, Q nearer it."""
    dx, dy = x - CAM[0], y - CAM[1]
    n = math.hypot(dx, dy)
    ux, uy = dx / n, dy / n
    return (CAM[0] + ux * LINE, CAM[1] + uy * LINE), (CAM[0] + ux * (LINE - 40), CAM[1] + uy * (LINE - 40))


def legs_of(x, y, apart=14.0):
    """Two legs either side of (x, y), across the camera's view."""
    dx, dy = x - CAM[0], y - CAM[1]
    n = math.hypot(dx, dy)
    sx, sy = -dy / n * apart / 2, dx / n * apart / 2
    return [sight(x + sx, y + sy), sight(x - sx, y - sy)]


def person(pid, x, y, cls=0, seen=0.0):
    p = Person(pid, x, y, 20.0, seen, cls=cls)
    return p


# ------------------------------------------------------------------ geometry
def test_offset_measures_sideways_and_back_towards_the_camera():
    ray = sight(480, 300)                    # straight up the floor from the camera
    side, along = fu.offset(500, 300, ray)
    assert abs(side) == pytest.approx(20) and along == pytest.approx(300 - (600 - LINE))
    assert fu.offset(480, 100, ray)[1] < 0   # past the touch line: the low camera can't see legs there
    assert fu.offset(1, 1, ((5, 5), (5, 5))) is None
    assert fu.along_ray(ray, 0) == pytest.approx(ray[0])


# ------------------------------------------------------------------ correct
def test_people_move_sideways_onto_their_legs_and_keep_their_distance():
    f = fu.Fusion(SIZE)
    true = (430.0, 320.0)
    seen_by_ai = (470.0, 330.0)              # 40 px off sideways, 10 px further
    out = f.correct([(*seen_by_ai, 20.0, 0, 0.3, 1.1)], legs_of(*true))
    x, y = out[0][:2]
    # on the true line of sight...
    assert abs(fu.offset(x, y, sight(*true))[0]) < 1.0
    # ...at the AI Camera's distance from the low camera
    assert math.dist((x, y), CAM) == pytest.approx(math.dist(seen_by_ai, CAM), abs=3)
    assert out[0][2:] == (20.0, 0, 0.3, 1.1)
    h = f.health()
    assert h["pairs"] == 1 and h["corrected"] == 1 and 0.05 < h["side_med"] < 0.1
    assert f.health()["pairs"] == 0          # (each window starts afresh)


def test_pets_far_people_and_people_past_the_line_stay_where_the_ai_camera_put_them():
    f = fu.Fusion(SIZE)
    rays = legs_of(480, 300)
    cat = (490.0, 300.0, 15.0, 16)
    far = (700.0, 300.0, 20.0, 0)            # well off to the side of the rays
    past = (482.0, 60.0, 20.0, 0)            # beyond the touch line, on the same line of sight
    assert f.correct([cat, far, past], rays) == [cat, far, past]
    assert f.correct([far], []) == [far]


def test_two_people_side_by_side_each_take_their_own_legs():
    f = fu.Fusion(SIZE)
    a, b = (400.0, 330.0), (560.0, 330.0)
    rays = legs_of(*a) + legs_of(*b)
    out = f.correct([(a[0] + 18, a[1], 20.0, 0), (b[0] - 18, b[1], 20.0, 0)], rays)
    assert abs(fu.offset(*out[0][:2], sight(*a))[0]) < 1.5
    assert abs(fu.offset(*out[1][:2], sight(*b))[0]) < 1.5


# ------------------------------------------------------------------ support
def test_someone_the_ai_camera_loses_stays_while_the_low_camera_sees_their_legs():
    f = fu.Fusion(SIZE)
    kid = person(1, 450.0, 320.0)
    rays = legs_of(452.0, 321.0)
    assert f.support([kid], [(451.0, 320.0, 20.0, 0)], rays, 10.0, 170.0) == []   # the AI Camera has them
    extra = f.support([kid], [], rays, 12.0, 170.0)                               # lost in the dark
    assert len(extra) == 1
    x, y, r, cls, size, height = extra[0]
    assert math.dist((x, y), (452, 321)) < 6 and cls == 0 and size == 0.0 and height == 0.0
    assert f.support([kid], [], [], 12.5, 170.0) == []                             # no legs, no hold
    assert f.support([kid], [], rays, 10.0 + f.HOLD + 0.1, 170.0) == []            # not for ever
    assert f.health()["held"] == 1


def test_a_hold_counts_from_the_ai_cameras_own_sighting():
    """Someone new the AI Camera misses straight away: held from when the tracker made them."""
    f = fu.Fusion(SIZE)
    kid = person(7, 450.0, 320.0, seen=100.0)
    rays = legs_of(450.0, 320.0)
    assert f.support([kid], [], rays, 101.0, 170.0)
    kid.seen = 105.0                                   # (held: the tracker's seen moves on)
    assert f.support([kid], [], rays, 105.0, 170.0)
    assert f.support([kid], [], rays, 100.0 + f.HOLD + 0.5, 170.0) == []


def test_pets_are_not_held_and_people_who_leave_are_forgotten():
    f = fu.Fusion(SIZE)
    cat = person(2, 450.0, 320.0, cls=16)
    assert f.support([cat], [], legs_of(450, 320), 1.0, 170.0) == []
    kid = person(3, 450.0, 320.0)
    f.support([kid], [(450.0, 320.0, 20.0, 0)], [], 1.0, 170.0)
    assert 3 in f.ai_seen
    f.support([], [], [], 2.0, 170.0)
    assert f.ai_seen == {}


# ------------------------------------------------------------------ place
def test_a_touch_lands_under_the_person_who_made_it():
    f = fu.Fusion(SIZE)
    foot = (430.0, 330.0)
    ray = sight(*foot)
    kid = person(1, 433.0, 326.0)
    x, y = f.place(ray[0], ray, [kid])
    assert math.dist((x, y), foot) < 8                       # not out on the touch line
    assert math.dist(ray[0], foot) > 100
    assert f.place(ray[0], ray, []) == ray[0]                # nobody the AI Camera sees: the line
    pointer = person(9, 433.0, 326.0, cls=-2)
    assert f.place(ray[0], ray, [pointer]) == ray[0]         # (the mouse isn't on the floor)
    h = f.health()
    assert h["touches"] == 3 and h["placed"] == 1


def test_a_touch_goes_to_the_nearest_line_of_sight_and_a_pet_counts():
    f = fu.Fusion(SIZE)
    ray = sight(500, 300)
    near = person(1, 505.0, 300.0)
    beside = person(2, 545.0, 300.0)
    cat = person(3, 493.0, 420.0, cls=16)                    # (on the line of sight: it passes x=492 there)
    x, y = f.place(ray[0], ray, [beside, near])
    assert math.dist((x, y), (500, 300)) < 8
    x, y = f.place(ray[0], ray, [cat])
    assert math.dist((x, y), (492, 420)) < 2


# ------------------------------------------------------------------ a room full of people
def test_in_a_simulated_room_the_two_cameras_together_beat_the_ai_camera_alone():
    """Kids walking about; the AI Camera off by a hand's width sideways (and a bit in distance),
    the low camera's directions exact. Inside its view, people end up much nearer the truth,
    and every touch lands near the foot instead of on the touch line."""
    rng = random.Random(4)
    f = fu.Fusion(SIZE)
    alone, together, line_err, placed_err = [], [], [], []
    for _ in range(400):
        truth = [(rng.uniform(250, 710), rng.uniform(230, 520)) for _ in range(rng.randint(1, 3))]
        truth = [t for t in truth if math.dist(t, CAM) < LINE - 20]
        ai = []
        for x, y in truth:
            dx, dy = x - CAM[0], y - CAM[1]
            n = math.hypot(dx, dy)
            side = rng.gauss(0, 22) + 12                 # (a little bias too: a slightly-off calibration)
            ai.append((x - dy / n * side + dx / n * rng.gauss(0, 10),
                       y + dx / n * side + dy / n * rng.gauss(0, 10), 20.0, 0))
        rays = [r for t in truth for r in legs_of(*t)]
        fused = f.correct(ai, rays)
        for t, a, b in zip(truth, ai, fused):
            alone.append(math.dist(t, a[:2]))
            together.append(math.dist(t, b[:2]))
        people = [person(i, *b[:2]) for i, b in enumerate(fused)]
        for t in truth:
            ray = sight(*t)
            line_err.append(math.dist(t, ray[0]))
            placed_err.append(math.dist(t, f.place(ray[0], ray, people)))
    med = lambda v: sorted(v)[len(v) // 2]                 # noqa: E731
    assert med(together) < 0.6 * med(alone)
    assert med(placed_err) < 0.25 * med(line_err)
    h = f.health()
    assert h["pairs"] > 300 and h["side_med"] > 0.02


def test_the_tracker_keeps_a_toddler_the_ai_camera_keeps_losing():
    """Seen by the AI Camera one frame in four (the dark): alone, the tracker drops them between
    sightings; with the low camera's legs, they stay on the floor the whole time."""
    def run(with_noir):
        tracker = PeopleTracker(keep=0.3)
        f = fu.Fusion(SIZE)
        present, now = 0, 0.0
        for frame in range(120):
            now += 0.1
            x, y = 400.0 + frame * 1.5, 340.0
            pts = [(x, y, 20.0, 0)] if frame % 8 == 0 else []
            if with_noir:
                rays = legs_of(x, y)
                pts = f.correct(pts, rays) + f.support(tracker.people, pts, rays, now, tracker.match_dist)
            people = tracker.update(pts, now) if pts else tracker.expire(now)
            present += bool(people)
        return present
    assert run(False) < 60
    assert run(True) >= 118


# ------------------------------------------------------------------ the pond's side of the messages
def _reader(monkeypatch, now=100.0):
    from koipond import sensors
    sock = Mock()
    sock.recv.side_effect = [BlockingIOError()]
    monkeypatch.setattr(sensors.socket, "socket", lambda *a: sock)
    monkeypatch.setattr(sensors, "time", types.SimpleNamespace(time=lambda: now))
    return sensors.Sensors()


def _send(r, *packets):
    r.sock.recv.side_effect = [json.dumps(p).encode() for p in packets] + [BlockingIOError()]


def frac(pt):
    return [pt[0] / SIZE[0], pt[1] / SIZE[1]]


def test_touch_messages_bring_their_lines_of_sight(monkeypatch):
    r = _reader(monkeypatch)
    scene = Mock(w=SIZE[0], h=SIZE[1])
    foot = (430.0, 330.0)
    p, q = sight(*foot)
    legs = legs_of(*foot)
    _send(r, dict(kind="touch", src="noir", time=99.95, points=[frac(p)], near=[frac(q)],
                  legs=[[frac(a), frac(b)] for a, b in legs]))
    r.poll(scene, defer=True)
    assert len(r.actions) == 1 and r.actions[0].ray is not None
    assert r.actions[0].ray[0] == pytest.approx(p) and r.actions[0].ray[1] == pytest.approx(q)
    got = r.rays()
    assert len(got) == 2 and got[0][0] == pytest.approx(legs[0][0])
    f = fu.Fusion(SIZE)
    r.place([person(1, 433.0, 326.0)], f)
    assert math.dist(r.actions[0], foot) < 8
    poked = []
    scene.poke = lambda x, y: poked.append((x, y))
    r.dispatch(scene)
    assert len(poked) == 1 and math.dist(poked[0], foot) < 8


def test_older_helpers_and_broken_lines_of_sight_still_give_touches(monkeypatch):
    r = _reader(monkeypatch)
    scene = Mock(w=SIZE[0], h=SIZE[1])
    _send(r, dict(kind="touch", src="old", time=99.90, points=[[.5, .6]]),
          dict(kind="touch", src="bad", time=99.91, points=[[.2, .6]], near=[["x", 1]], legs=[[1, 2]]),
          dict(kind="touch", src="huge", time=99.92, points=[[.8, .6]], near=[[1e9, 1]],
               legs=[[[float("nan"), 0], [0, 0]]]),
          dict(kind="touch", src="short", time=99.93, points=[[.3, .2], [.4, .2]], near=[[.3, .3]]))
    r.poll(scene, defer=True)
    assert len(r.actions) == 5
    assert all(a.ray is None for a in r.actions)
    assert r.rays() == []
    r.place([person(1, 480.0, 324.0)], fu.Fusion(SIZE))    # (nothing to place: unchanged)
    assert r.actions[0] == (480.0, 324.0)


def test_legs_are_matched_to_the_moment_of_the_ai_cameras_picture(monkeypatch):
    r = _reader(monkeypatch, now=100.0)
    scene = Mock(w=SIZE[0], h=SIZE[1])
    early, late = legs_of(400, 330), legs_of(560, 330)
    _send(r, dict(kind="touch", src="noir", time=99.70, points=[], legs=[[frac(a), frac(b)] for a, b in early]),
          dict(kind="touch", src="noir", time=99.95, points=[], legs=[[frac(a), frac(b)] for a, b in late]),
          dict(kind="touch", src="brio", time=99.96, points=[], legs=[]))
    r.poll(scene, defer=True)
    assert r.rays(99.72)[0][0] == pytest.approx(early[0][0])     # (the AI picture was taken then)
    assert r.rays(99.93)[0][0] == pytest.approx(late[0][0])
    assert r.rays()[0][0] == pytest.approx(late[0][0])
    assert r.rays(99.40) == []                                   # nothing near that moment
    assert len(r.rays(99.95)) == 2                               # (the brio saw no legs: adds none)


def test_lines_of_sight_follow_the_keystone(tmp_path, monkeypatch):
    from koipond.keystone import Keystone
    r = _reader(monkeypatch)
    scene = Mock(w=SIZE[0], h=SIZE[1])
    ks = Keystone(tmp_path)
    r.set_keystone(ks)
    ks.corners = [[.1, 0], [.9, 0], [.9, 1], [.1, 1]]              # pinned in after the helper's map
    r.set_keystone(ks)
    _send(r, dict(kind="touch", src="noir", time=99.95, map_id="m", points=[[.5, .5]], near=[[.5, .6]],
                  legs=[[[.25, .5], [.25, .6]]]))
    r.poll(scene, defer=True)
    (px, py), (qx, qy) = r.actions[0].ray
    assert px == pytest.approx(480) and qy > py
    (lx, ly), _ = r.rays()[0]
    assert lx == pytest.approx((240 - 96) / 0.8)       # (as a point there moves: 160 -> 80 in test_floor_input)


def test_the_body_classes_are_the_ones_fusion_moves():
    assert 0 in BODY and 16 not in BODY


# ------------------------------------------------------------------ in the running pond
def _run_pond(tmp_path, monkeypatch, *, seconds=5.0, late=0.0, pace=1.0, sway=0.05, conf="", snap=None,
              present=None, rest=""):
    """The whole loop for `seconds`: the AI Camera puts a walking child 30 px off sideways, the
    low camera sends their legs (showing the floor `late` seconds before each frame's stamp) and a
    stomp now and then. Returns (what reached the tracker, the stomps, metrics rows, events)."""
    import os
    import threading
    import time as real_time

    import pygame

    from koipond import app, camera, config, sensors
    from koipond.geometry import Mapper
    from koipond.pond import Pond
    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    path = tmp_path / "config.toml"
    path.write_text('[rest]\nnight = ""\n' + rest + '[camera]\nprocess = false\n[sensors]\nenabled = true\n'
                    '[datalog]\nmetrics_seconds = 2\n[weather]\nenabled = false\n[learn]\nvoice = false\n'
                    '[align]\nenabled = false\n' + conf)
    dc = config.load(str(path))["display"]
    W, H = int(dc["width"]), int(dc["height"])
    Mapper((640, 480), (W, H), [[W / 640, 0, 0], [0, H / 480, 0], [0, 0, 1]]).save(tmp_path / "calibration.json")
    cam = (W / 2, H + 0.1 * H)                    # the low camera, just off the floor's bottom edge
    t0 = real_time.monotonic()

    def truth(at=None):
        t = (real_time.monotonic() if at is None else at) - t0
        return W * (0.35 + sway * math.sin(pace * t)), H * 0.62

    def los(x, y, line=0.75 * H):
        dx, dy = x - cam[0], y - cam[1]
        n = math.hypot(dx, dy)
        ux, uy = dx / n, dy / n
        return ((cam[0] + ux * line) / W, (cam[1] + uy * line) / H), \
               ((cam[0] + ux * (line - 30)) / W, (cam[1] + uy * (line - 30)) / H)

    class FakeWorker:
        def __init__(self, cc, mapper, shared, *a, **k):
            self.shared = shared
            self.snapshot_request = types.SimpleNamespace(set=snap or (lambda *a: None), is_set=lambda: False)
            self.halt = threading.Event()
            self.check = camera.CheckLink()
            shared.set_status("ai")

        def run(self):
            while not self.halt.wait(1 / 30):
                taken = real_time.monotonic() - 0.03
                x, y = truth(taken)
                dx, dy = x - cam[0], y - cam[1]
                n = math.hypot(dx, dy)
                self.shared.counters["frames"] += 1
                self.shared.counters["inferences"] += 1
                if present is not None and not present(taken - t0):
                    self.shared.publish([], "ai", taken)
                    continue
                self.shared.publish([(x - dy / n * 30, y + dx / n * 30, 20.0, 0, 0.3, 1.1)], "ai", taken)

        def start(self):
            threading.Thread(target=self.run, daemon=True).start()

        def stop(self):
            self.halt.set()

        def join(self, timeout=None):
            pass

    sent = {"last": 0.0, "stomps": 0}

    class FakeSock:
        def bind(self, addr):
            pass

        def setblocking(self, flag):
            pass

        def close(self):
            pass

        def recv(self, n):
            now = real_time.time()
            if now - sent["last"] < 1 / 25:
                raise BlockingIOError
            sent["last"] = now
            x, y = truth(real_time.monotonic() - late)
            legs = [los(x - 6, y), los(x + 6, y)]
            if present is not None and not present(real_time.monotonic() - t0):
                return json.dumps(dict(kind="touch", src="noir", time=now, map_id="", points=[], light=60,
                                       legs=[])).encode()
            msg = dict(kind="touch", src="noir", time=now, map_id="", points=[], light=60,
                       legs=[[list(p), list(q)] for p, q in legs])
            if int(now * 2) % 3 == 0 and sent["stomps"] < 5:       # a stomp now and then
                sent["stomps"] += 1
                p, q = los(x + 6, y)
                msg.update(points=[list(p)], near=[list(q)])
            return json.dumps(msg).encode()

    monkeypatch.setattr(camera, "CameraWorker", FakeWorker)
    monkeypatch.setattr(sensors.socket, "socket", lambda *a: FakeSock())
    to_tracker, pokes = [], []
    real_update = PeopleTracker.update

    def update(self, points, now, lag=0.0):
        if points:
            to_tracker.append((truth(), [tuple(p[:2]) for p in points]))
        return real_update(self, points, now, lag)
    monkeypatch.setattr(PeopleTracker, "update", update)
    monkeypatch.setattr(Pond, "poke", lambda self, x, y: pokes.append(((x, y), truth())))
    monkeypatch.setattr(app, "setup", lambda *a, **k: pytest.fail("setup ran"))
    real_get = pygame.event.get

    def get(*a, **k):
        out = list(real_get(*a, **k))
        if real_time.monotonic() - t0 > seconds:
            out.append(pygame.event.Event(pygame.QUIT))
        return out
    monkeypatch.setattr(pygame.event, "get", get)
    args = types.SimpleNamespace(config=str(path), windowed=True, no_camera=False, demo=False, debug=False,
                                 no_log=False, fps=30, frames=0, screenshot=None, scene="koi")
    assert app.run(args) == 0
    rows, events = [], []
    for f in sorted((tmp_path / "logs").glob("metrics-*.jsonl")):
        rows += [json.loads(line) for line in open(f)]
    for f in sorted((tmp_path / "logs").glob("events-*.jsonl")):
        events += [json.loads(line) for line in open(f)]
    return to_tracker, pokes, rows, events, cam


def test_the_running_pond_uses_both_cameras(tmp_path, monkeypatch):
    """People reach the tracker on their legs' lines of sight, the stomps ripple under the foot,
    and the metrics say how far apart the two cameras were."""
    to_tracker, pokes, rows, _, cam = _run_pond(tmp_path, monkeypatch)

    def sideways(true_xy, xy):
        dx, dy = true_xy[0] - cam[0], true_xy[1] - cam[1]
        n = math.hypot(dx, dy)
        return abs((xy[0] - true_xy[0]) * dy / n - (xy[1] - true_xy[1]) * dx / n)

    late = to_tracker[len(to_tracker) // 3:]
    assert len(late) > 20
    errors = sorted(sideways(t, pts[0]) for t, pts in late)
    assert errors[len(errors) // 2] < 6, errors[:5]                 # (30 px off without the low camera)
    assert pokes, "no stomp reached the pond"
    for (x, y), (tx, ty) in pokes:
        assert math.dist((x, y), (tx, ty)) < 45                     # under the child, not out on the touch line
    fused = [r["fusion"] for r in rows if r.get("fusion", {}).get("pairs")]
    assert fused and 0.02 < fused[-1]["side_med"] < 0.1
    assert fused[-1]["tuned"] == {"offset_ms": 0, "side": 0.1, "pair": 0.07, "hold_s": 6.0, "gain": 1.0}


def test_the_running_pond_tunes_itself_and_remembers(tmp_path, monkeypatch):
    """The NoIR's frames show the floor 80 ms before their stamps: the running pond works that
    out from a child running about, says so in the log, and keeps it for next time."""
    monkeypatch.setattr(fu.Tuner, "EVERY", 1.0)
    monkeypatch.setattr(fu.Tuner, "MIN_TIMING", 20)
    monkeypatch.setattr(fu.Tuner, "MIN_GAPS", 30)
    _, _, rows, events, _ = _run_pond(tmp_path, monkeypatch, seconds=12.0, late=0.08, pace=3.0, sway=0.12)
    saved = json.loads((tmp_path / "fusion.json").read_text())
    # (on its way to 80: it moves part way a minute. Under a busy test machine the stand-in
    # cameras' frames come late too, and it measures that as well: up to ~120)
    assert 25 <= saved["offset_ms"] <= 140, saved
    tuned = [e for e in events if e["type"] == "fusion_tuned"]
    assert tuned and tuned[-1]["offset_ms"] == saved["offset_ms"]
    assert rows[-1]["fusion"]["tuned"]["offset_ms"] in {e["offset_ms"] for e in tuned}   # (as it was then)
    f = fu.Fusion(SIZE, tmp_path / "fusion.json", tune=True)      # next start: carries on from there
    assert f.settings()["offset_ms"] == saved["offset_ms"]


# ------------------------------------------------------------------ the tuner
def _room(f, seconds, *, late=0.0, ai_side=12.0, apart=14.0, kids=2, lost=None, seed=1, speed=2.0,
          zigzag=None, ahead=0.15):
    """A simulated room, the pond's way round: kids walking sideways in front of the low camera,
    whose frames (20 a second) show the floor `late` seconds before their stamp; the AI Camera
    (30 a second, its pictures reaching the pond 0.1 s later) off sideways by ai_side px (sd).
    lost: (seen_s, missing_s): the AI Camera sees each kid for seen_s, then loses them."""
    from collections import deque
    rng = random.Random(seed)
    tracker = PeopleTracker()
    history = {"noir": deque(maxlen=64)}
    errors = []
    lanes = [(300 + 180 * k, 330 + 30 * k, 0.7 * k) for k in range(kids)]     # (kids a little apart)

    def kid(k, t):
        cx, y, phase = lanes[k]
        if zigzag:                               # (back and forth every `zigzag` seconds, at 300 px/s)
            u = (t + 0.13 * k) / zigzag
            return cx + 90 * (2 * abs(u - math.floor(u + 0.5)) - 0.5), y
        return cx + 70 * math.sin(speed * (1 + 0.37 * k) * t + phase), y      # (each at their own pace)

    queue = []                                   # AI pictures on their way to the pond
    t, noir_next, ai_next = 0.0, 0.0, 0.0
    while t < seconds:
        t = round(t + 1 / 500, 6)
        if t >= noir_next:                       # a low camera frame: the floor at t, stamped t + late
            noir_next += 1 / 19.3 + rng.uniform(-0.004, 0.004)     # (not locked to the AI Camera's)
            rays = [r for k in range(kids) for r in legs_of(*kid(k, t), apart=apart)]
            history["noir"].append((t + late + 0.0, rays))
        if t >= ai_next:
            ai_next += 1 / 29.7
            pts = []
            for k in range(kids):
                if lost and (t + 1.7 * k) % sum(lost) > lost[0]:
                    continue
                x, y = kid(k, t)
                dx, dy = x - CAM[0], y - CAM[1]
                n = math.hypot(dx, dy)
                e = rng.gauss(0, ai_side)
                pts.append((x - dy / n * e, y + dx / n * e, 20.0, 0, 0.3, 1.1))
            queue.append((t, pts, [kid(k, t) for k in range(kids)]))
        while queue and t - queue[0][0] >= 0.1:
            at, pts, truth = queue.pop(0)
            seen = {"noir": [fr for fr in history["noir"] if fr[0] <= t + late and t - fr[0] <= 1.0]}
            if f.tuner:
                f.tuner.observe(at, pts, tracker.people, seen, t, tracker.match_dist)
            rays = fu.frame_near(seen, at + f.offset, 0.1) or []
            extra = f.support(tracker.people, pts, rays, t, tracker.match_dist)
            fixed = f.correct(pts, rays)
            for p in fixed:
                errors.append(min(math.dist(p[:2], tr) for tr in truth))
            tracker.update(fixed + extra, t)
            if f.tuner:
                f.tuner.predicted(at, tracker.people, ahead, 0.25, tracker.still_speed)
                f.tuner.step(t)
    return sorted(errors)[len(errors) // 2] if errors else None


@pytest.fixture
def quick(monkeypatch):
    """The tuner on a shorter clock, so a few simulated minutes are enough."""
    monkeypatch.setattr(fu.Tuner, "EVERY", 10.0)
    monkeypatch.setattr(fu.Tuner, "MIN_TIMING", 120)


def test_the_tuner_finds_how_late_the_low_cameras_frames_are(tmp_path, quick):
    """The NoIR's frames stamped 120 ms after the moment they show (its pipeline, or its clock):
    the tuner finds it, and the kids end up nearer where they really are."""
    f = fu.Fusion(SIZE, tmp_path / "fusion.json", tune=True)
    before = _room(fu.Fusion(SIZE), 40, late=0.12)
    after = _room(f, 240, late=0.12)
    assert abs(f.offset - 0.12) < 0.03, f.settings()
    assert after < 0.7 * before
    saved = json.loads((tmp_path / "fusion.json").read_text())
    assert abs(saved["offset_ms"] - 120) < 30


def test_with_no_delay_the_timing_stays_put(tmp_path, quick):
    f = fu.Fusion(SIZE, tune=True)
    _room(f, 200, late=0.0)
    assert abs(f.offset) < 0.02


@pytest.mark.parametrize("ai_side, lo, hi", [(8.0, 0.04, 0.06), (45.0, 0.17, 0.20)])
def test_the_match_width_follows_how_far_off_the_ai_camera_is(quick, ai_side, lo, hi):
    f = fu.Fusion(SIZE, tune=True)
    _room(f, 150, ai_side=ai_side, kids=1)
    assert lo <= f.side / f.unit <= hi, f.settings()


@pytest.mark.parametrize("apart, lo, hi", [(14.0, 0.03, 0.045), (44.0, 0.09, 0.12)])
def test_the_leg_spacing_follows_how_far_apart_legs_look(quick, apart, lo, hi):
    f = fu.Fusion(SIZE, tune=True)
    _room(f, 150, apart=apart, kids=1, ai_side=6.0)
    assert lo <= f.pair / f.unit <= hi, f.settings()


def test_the_hold_time_follows_how_long_the_ai_camera_loses_kids(quick, monkeypatch):
    monkeypatch.setattr(fu.Tuner, "MIN_LOST", 6)
    short = fu.Fusion(SIZE, tune=True)
    _room(short, 240, lost=(2.0, 2.5), kids=1)           # (lost for 2.5 s at a time)
    assert 2.8 <= short.hold <= 4.5, short.settings()
    long_ = fu.Fusion(SIZE, tune=True)
    _room(long_, 300, lost=(2.0, 9.0), kids=1)           # (lost for longer than the 6 s it starts with)
    assert long_.hold >= 9.0, long_.settings()
    assert long_.hold <= fu.Tuner.LIMITS["hold"][1]


def test_learned_settings_come_back_and_bad_ones_are_not_used(tmp_path, caplog):
    path = tmp_path / "fusion.json"
    path.write_text(json.dumps({"offset_ms": 80, "side": 0.06, "pair": 0.05, "hold_s": 4.0}))
    f = fu.Fusion(SIZE, path, tune=True)
    assert f.settings() == {"offset_ms": 80, "side": 0.06, "pair": 0.05, "hold_s": 4.0, "gain": 1.0}
    for bad in ('{"offset_ms": 900, "side": 0.06, "pair": 0.05, "hold_s": 4}', '[1, 2]', 'not json',
                '{"offset_ms": 80, "side": "wide", "pair": 0.05, "hold_s": 4}', '{"side": 0.06}'):
        path.write_text(bad)
        f = fu.Fusion(SIZE, path, tune=True)
        assert f.settings() == {"offset_ms": 0, "side": 0.1, "pair": 0.07, "hold_s": 6.0, "gain": 1.0}, bad
    assert "learning the settings again" in caplog.text
    plain = fu.Fusion(SIZE, path)                           # tune = false: the defaults, nothing read
    assert plain.tuner is None and plain.settings()["side"] == 0.1


def test_the_tuner_never_leaves_its_limits(quick):
    """Nonsense evidence: wild AI Camera errors, legs far apart, lost for ages."""
    f = fu.Fusion(SIZE, tune=True)
    _room(f, 200, ai_side=400.0, apart=200.0, lost=(0.3, 30.0), kids=3, late=0.0, speed=6.0)
    for key, value in (("offset", f.offset), ("side", f.side / f.unit), ("pair", f.pair / f.unit),
                       ("hold", f.hold)):
        lo, hi = fu.Tuner.LIMITS[key]
        assert lo <= value <= hi, (key, value)


def test_a_noisy_low_camera_does_not_widen_the_match_width(quick):
    """Legs that are really the moving picture (no infrared filter): scattered everywhere, they
    must not teach the pond to grab legs from further away."""
    f = fu.Fusion(SIZE, tune=True)
    rng = random.Random(3)
    for k in range(3000):
        x, y = 480 + rng.uniform(-100, 100), 330 + rng.uniform(-40, 40)
        noise = [sight(x + rng.uniform(-160, 160), y) for _ in range(rng.randint(1, 2))]
        f.tuner._clear_match((x, y, 20.0, 0), noise, fu.Tuner.GATE * f.unit)
    f.tuner.step(0.0)
    f.tuner.step(fu.Tuner.EVERY)
    assert f.side / f.unit <= fu.Fusion.SIDE



def test_the_prediction_follows_how_children_move(quick):
    """Walking steadily: a straight-line guess of where they'll be is about right. Toddlers
    zig-zagging back and forth: less of it is better (it overshoots every turn)."""
    steady = fu.Fusion(SIZE, tune=True)
    _room(steady, 240, kids=1, ai_side=4.0, speed=2.5)
    zig = fu.Fusion(SIZE, tune=True)
    _room(zig, 240, kids=1, ai_side=4.0, zigzag=0.35)
    assert steady.gain >= 0.8, steady.settings()
    assert zig.gain <= steady.gain - 0.2, (zig.settings(), steady.settings())
    lo, hi = fu.Tuner.LIMITS["gain"]
    assert lo <= zig.gain <= hi


# ------------------------------------------------------------------ drift
def test_drift_checks_the_ai_camera_first_then_relearns_the_noir():
    d = fu.Drift()
    agree = {"pairs": 40, "side_med": 0.03, "lone": 50, "unmatched": 2}
    apart = {"pairs": 40, "side_med": 0.12, "lone": 50, "unmatched": 5}
    assert [d.window(apart, 10.0 * i) for i in range(2)] == [None, None]
    assert d.window(agree, 20.0) is None                 # (agreeing again: start counting afresh)
    assert [d.window(apart, 30.0 + i) for i in range(3)] == [None, None, "check"]
    assert d.window(apart, 40.0) is None                 # (one check at a time)
    assert d.checked({"ok": False, "aborted": "someone walked on"}, 50.0) is None
    assert d.checked({"ok": True}, 60.0) == "relearn"    # the AI Camera's fine: the NoIR moved
    assert [d.window(apart, 70.0 + i) for i in range(5)] == [None] * 5    # (rests half an hour)
    assert d.window(apart, 2000.0) == "check"             # (still apart after the rest: straight away)
    assert d.checked({"ok": True, "moved": True}, 2010.0) is None          # the AI Camera had moved


def test_drift_notices_legs_that_line_up_with_nobody():
    """The NoIR turned on its mount: its legs no longer pass near the one person on the floor."""
    d = fu.Drift()
    lost = {"pairs": 0, "lone": 60, "unmatched": 55}
    assert [d.window(lost, i) for i in range(3)] == [None, None, "check"]
    quiet = fu.Drift()                                     # (a quiet floor proves nothing either way)
    assert [quiet.window({"pairs": 0, "lone": 3, "unmatched": 3}, i) for i in range(5)] == [None] * 5
    assert fu.Drift().window({"pairs": "x", "lone": None}, 1.0) is None


def test_fusion_counts_a_lone_person_the_legs_miss():
    f = fu.Fusion(SIZE)
    rays = legs_of(480, 330)
    f.correct([(470.0, 330.0, 20.0, 0)], rays)            # on their legs
    f.correct([(140.0, 300.0, 20.0, 0)], rays)            # nowhere near the only legs seen
    f.correct([(470.0, 330.0, 20.0, 0), (140.0, 300.0, 20.0, 0)], rays)   # (two people: not counted)
    h = f.health()
    assert h["lone"] == 2 and h["unmatched"] == 1
