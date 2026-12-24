"""The projected picture (called a TV every frame, a cat now and then) and other things that stay put
aren't pets or toys; people always count, moving or standing still. Boxes and scores are the ones a real
room logged (2.11.4, 91-class COCO ids: 0 person, 16 cat, 26 backpack, 30 handbag, 71 tv, 72 laptop)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from koipond.fixtures import Fixtures, iou, same_thing  # noqa: E402

WANTED = {0, 16, 17, 33, 36, 87}
PICTURE = (320, 236, 620, 460)          # the detector's box round the whole picture
HZ = 15.0


def frames(fx, seconds, extra=lambda t: [], start=0.0, picture=True, tv=0.45):
    """Run `seconds` of inferences; returns {t: hidden indices} for frames where extra() added boxes.
    Each frame has the picture as a TV and a laptop, and a weak cat, as the real logs do."""
    out = {}
    n = int(seconds * HZ)
    for k in range(n):
        t = start + k / HZ
        dets = []
        if picture:
            dets += [(*PICTURE, 71, tv), (PICTURE[0] + 4, PICTURE[1] - 6, 600, 450, 72, 0.32),
                     (*PICTURE, 16, 0.22)]
        more = extra(t)
        base = len(dets)
        dets += more
        hidden = fx.update(dets, t)
        if more:
            out[round(t, 2)] = {i - base for i in hidden if i >= base}
    return out


def test_the_picture_called_a_cat_is_not_a_visitor_once_learned():
    fx = Fixtures(WANTED)
    # the real one: a 0.562 "cat" a bit smaller than the picture box, while the picture showed bubbles
    cat = (348, 160, 560, 340, 16, 0.562)
    early = frames(fx, 5, extra=lambda t: [cat] if 4.0 <= t < 4.1 else [])
    assert early and all(v == set() for v in early.values())     # not learned yet: still counts
    late = frames(fx, 40, start=5.0, extra=lambda t: [cat] if t >= 44.0 else [])
    assert late and all(v == {0} for v in late.values()), late
    # and the logged fixture says what it was
    new = fx.take_new()
    assert len(new) == 1 and new[0].cls == 71 and new[0].summary()["seen"] >= 0.5


def test_a_sure_detection_on_the_picture_still_counts():
    fx = Fixtures(WANTED)
    got = frames(fx, 40, extra=lambda t: [(*PICTURE, 0, 0.75)] if t >= 39.0 else [])
    assert got and all(v == set() for v in got.values())


def test_people_walking_across_the_picture_count():
    fx = Fixtures(WANTED)

    def walker(t):
        if t < 30:
            return []
        x = 100 + (t - 30) * 40                       # across the picture in 10 s
        return [(x, 220, 90, 160, 0, 0.5), (x + 10, 200, 260, 300, 0, 0.42)]
    got = frames(fx, 42, extra=walker)
    assert got and all(v == set() for v in got.values())


def test_someone_standing_still_for_minutes_still_counts():
    fx = Fixtures(WANTED)
    # a person who stays put: mostly "person", now and then also a weak suitcase on the same box
    still = (250, 300, 110, 170)

    def kid(t):
        d = [(*still, 0, 0.48 + 0.04 * ((int(t * 7) % 3) - 1))]
        if int(t) % 4 == 0:
            d.append((*still, 32, 0.2))
        return d
    got = frames(fx, 180, extra=kid)
    assert all(0 not in v for v in got.values())
    assert [f.cls for f in fx.take_new()] == [71]    # the picture's box only
    assert all(f.cls != 32 or f.vis > f.non for f in fx.items)


def test_a_bag_left_on_the_floor_is_not_a_teddy_bear():
    fx = Fixtures(WANTED)
    bag = (240, 60, 140, 140)

    def floor(t):
        d = [(*bag, 30, 0.5), (*bag, 26, 0.27), (238, 61, 138, 141, 0, 0.3)]
        if t >= 40:
            d.append((242, 60, 145, 140, 87, 0.45))  # now and then a teddy bear
            d.append((241, 61, 140, 142, 0, 0.42))   # or a person: people always count
        return d
    got = frames(fx, 42, extra=floor)
    late = {t: v for t, v in got.items() if t >= 40}
    assert late and all(v == {3} for v in late.values())


def test_a_person_on_the_picture_box_always_counts():
    fx = Fixtures(WANTED)
    # an adult close to the camera fills most of its view, much as the picture does
    got = frames(fx, 40, extra=lambda t: [(*PICTURE, 0, 0.45), (300, 220, 560, 420, 0, 0.44)] if t >= 39 else [])
    assert got and all(v == set() for v in got.values())


def test_a_new_picture_box_is_learned_again():
    fx = Fixtures(WANTED)
    frames(fx, 40)
    # the scene changes: the box round the picture is now different (no longer overlapping enough)
    moved = (330, 120, 300, 200)
    cat = (330, 120, 290, 190, 16, 0.5)

    def scene(t):
        return [(*moved, 71, 0.45)] + ([cat] if t in (41.0,) or t >= 79.0 else [])
    got = frames(fx, 40, start=40.0, picture=False, extra=scene)
    assert got[41.0] == set()                        # too soon after the change
    assert all(v == {1} for t, v in got.items() if t >= 79.0)


def test_a_short_black_screen_does_not_forget_the_picture():
    fx = Fixtures(WANTED)
    frames(fx, 60)
    frames(fx, 6, start=60.0, picture=False)         # the alignment check's black screen
    got = frames(fx, 1, start=66.0, extra=lambda t: [(*PICTURE, 16, 0.45)])
    assert all(v == {0} for v in got.values())


def test_nothing_learned_when_every_class_is_a_visitor():
    fx = Fixtures(None)
    assert frames(fx, 40, extra=lambda t: [(*PICTURE, 16, 0.5)]) and not fx.items


def test_overlap_helpers():
    assert iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0
    assert iou((0, 0, 10, 10), (20, 0, 10, 10)) == 0.0
    assert abs(iou((0, 0, 10, 10), (5, 0, 10, 10)) - 50 / 150) < 1e-9
    assert same_thing((348, 160, 560, 340), PICTURE)          # most of it inside, more than half its size
    assert not same_thing((250, 300, 110, 170), PICTURE)      # a person on the picture


def test_a_new_fixture_is_learned_among_lots_of_clutter():
    import random
    rnd = random.Random(3)
    fx = Fixtures(WANTED)
    # thirty places the detector keeps calling a chair, a book, a vase... (more than it keeps)
    spots = [(rnd.uniform(0, 640), rnd.uniform(0, 480), rnd.uniform(30, 120), rnd.uniform(30, 120))
             for _ in range(30)]
    t = 0.0
    for k in range(int(60 * HZ)):
        t = k / HZ
        fx.update([(*s, rnd.choice([61, 62, 75, 83, 85, 86]), 0.2) for s in spots if rnd.random() < 0.7], t)
    for k in range(int(40 * HZ)):          # then the picture comes on
        t = 60 + k / HZ
        fx.update([(*s, 75, 0.2) for s in spots if rnd.random() < 0.7] + [(*PICTURE, 71, 0.45)], t)
    assert any(f.cls == 71 and fx.settled(f, t) for f in fx.items)
    assert fx.update([(*PICTURE, 16, 0.5)], t + 0.07) == {0}


def test_the_alignment_checks_black_screen_does_not_forget_the_picture():
    for dark in (14, 20):                            # the check takes about 15 s
        fx = Fixtures(WANTED)
        frames(fx, 60)
        frames(fx, dark, start=60.0, picture=False)
        got = frames(fx, 1, start=60.0 + dark, extra=lambda t: [(*PICTURE, 16, 0.45)])
        assert got and all(v == {0} for v in got.values()), dark


def test_something_gone_for_good_is_forgotten():
    fx = Fixtures(WANTED)
    frames(fx, 60)
    frames(fx, 40, start=60.0, picture=False)        # the picture's off (night) for a while
    got = frames(fx, 1, start=100.0, picture=False, extra=lambda t: [(*PICTURE, 16, 0.45)])
    assert got and all(v == set() for v in got.values())


def test_a_sure_phantom_is_left_out_as_soon_as_the_picture_is_learned():
    fx = Fixtures(WANTED)
    # (the real one: 0.562 for a cat, on a picture called a TV at about 0.45)
    got = frames(fx, 17, extra=lambda t: [(*PICTURE, 16, 0.562)] if t >= 16.5 else [])
    assert got and all(v == {0} for v in got.values())
