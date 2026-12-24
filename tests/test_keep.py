"""Someone the camera was sure of stays at a lower score; a weak score never starts anyone.

The scores are the levels the stock model gives (it only has a few: 0.184, 0.223, 0.27, 0.32,
0.379, 0.438...). The person sitting still is the real one from the logs: scoring 0.22 to 0.38 for
minutes, over the 0.4 threshold now and then."""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from koipond.keep import Keep  # noqa: E402
from koipond.tracker import PeopleTracker  # noqa: E402

THR, KEEP, HZ = 0.4, 0.25, 15.0


def camera(keeper, dets, now):
    """The camera loop's rule: (x, y, cls, score) -> the points it publishes."""
    pts, used = [], []
    for x, y, cls, s in dets:
        use = s >= THR
        kept = not use and keeper is not None and s >= keeper.threshold and keeper.holds(x, y, cls, now)
        if use or kept:
            pts.append((x, y, 40.0, cls, 0.3, 0.0))
            used.append((x, y, cls, use))
    if keeper:
        keeper.update(used, now)
    return pts


def sitting(minutes, keeper, seed=7):
    """Someone sitting still just off the picture's edge; returns the ids the tracker gave them."""
    rnd = random.Random(seed)
    levels, weights = [0.184, 0.223, 0.27, 0.32, 0.379], [0.1, 0.35, 0.3, 0.15, 0.1]
    tracker = PeopleTracker()
    ids = set()
    for k in range(int(minutes * 60 * HZ)):
        t = k / HZ
        s = 0.438 if k == 0 or rnd.random() < 1 / 300 else rnd.choices(levels, weights)[0]
        x, y = -125 + rnd.uniform(-8, 8), 594 + rnd.uniform(-8, 8)
        for p in tracker.update(camera(keeper, [(x, y, 0, s)], t), t):
            ids.add(p.pid)
    return ids


def test_someone_sitting_still_is_one_visitor_not_dozens():
    without = sitting(10, None)
    with_keep = sitting(10, Keep(KEEP, 108, people=(0, 101, 102)))
    assert len(without) >= 10, len(without)       # what happened: a new visitor at each crossing
    assert len(with_keep) <= 2, len(with_keep)


def test_a_weak_score_never_starts_anyone():
    k = Keep(KEEP, 108)
    for n in range(300):
        assert camera(k, [(500, 300, 0, 0.379)], n / HZ) == []


def test_after_they_leave_a_weak_score_there_starts_nobody():
    k = Keep(KEEP, 108)
    assert camera(k, [(500, 300, 0, 0.5)], 0.0)
    assert camera(k, [(505, 300, 0, 0.32)], 0.1)          # still there, less sure
    assert camera(k, [], 0.5) == []
    assert camera(k, [(505, 300, 0, 0.32)], 1.5) == []    # gone for a second: needs a sure score again


def test_kept_only_close_to_where_they_were_and_the_same_kind():
    k = Keep(KEEP, 108, people=(0, 101, 102))
    camera(k, [(500, 300, 0, 0.5)], 0.0)
    assert camera(k, [(560, 340, 101, 0.3)], 0.1)          # a person, called a kid this time: same kind
    assert camera(k, [(800, 300, 0, 0.3)], 0.2) == []      # someone else, far away
    assert camera(k, [(560, 340, 16, 0.3)], 0.3) == []     # a weak cat next to them


def test_kept_people_must_be_seen_clearly_again_in_the_end():
    k = Keep(KEEP, 108, longest=10.0)
    camera(k, [(500, 300, 0, 0.5)], 0.0)
    t = 0.0
    while t < 10.0:
        t += 0.5
        assert camera(k, [(500, 300, 0, 0.3)], t)
    assert camera(k, [(500, 300, 0, 0.3)], 10.5) == []
    assert camera(k, [(500, 300, 0, 0.45)], 11.0)          # seen clearly: kept again from here
    assert camera(k, [(500, 300, 0, 0.3)], 11.5)


def test_a_kept_person_can_move_slowly():
    k = Keep(KEEP, 108)
    camera(k, [(100, 300, 0, 0.5)], 0.0)
    for n in range(1, 60):
        assert camera(k, [(100 + 10 * n, 300, 0, 0.3)], n * 0.2)
