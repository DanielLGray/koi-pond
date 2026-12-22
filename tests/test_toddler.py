"""The toddler scenes: bubble wrap, follow-me bubbles, colour pop, fireflies, paint, lava, moles."""
import math
import os
import random
import sys

import numpy as np
import pygame
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

from koipond.camera import ADULT, KID, TOY  # noqa: E402
from koipond.config import load  # noqa: E402
from koipond.people import POINTER  # noqa: E402
from koipond.scenes import SCENES, TITLES, make_scene  # noqa: E402
from koipond.tracker import Person, PeopleTracker  # noqa: E402

SIZE = (960, 540)
DT = 1 / 30
TODDLER = ("bubblewrap", "followme", "colorpop", "fireflies", "paint", "lava", "moles")


def cfg(surface=None, tmp_path=None):
    if surface is None:
        return load("/nonexistent")
    p = tmp_path / "c.toml"
    p.write_text(f'[floor]\nsurface = "{surface}"\n')
    return load(str(p))


def run(sc, seconds, points=lambda t: [], t0=0.0, tracker=None):
    tr = tracker or PeopleTracker()
    now = t0
    for _ in range(int(seconds / DT)):
        now += DT
        sc.update(DT, tr.update(points(now), now), now)
    return now


def test_they_are_all_in_the_rotation_with_titles():
    for name in TODDLER:
        assert name in SCENES and TITLES[name]


# ------------------------------------------------------------------ bubble wrap
def test_walking_pops_a_path_that_puffs_back_up():
    sc = make_scene("bubblewrap", SIZE, cfg(), seed=1)
    n = len(sc.full)
    assert n > 150 and all(sc.full)
    now = run(sc, 4, lambda t: [(80 + t * 200, 270, 40, 0, 0.2)])
    popped = n - sum(sc.full)
    assert popped >= 12 and sc.counters["popped"] == popped
    run(sc, 50, t0=now)                     # nobody: they puff back up after half a minute or so
    assert all(sc.full) and sc.counters["refills"] >= popped


def test_a_mostly_flat_sheet_gets_a_fresh_wave():
    sc = make_scene("bubblewrap", SIZE, cfg(), seed=1)
    for i in range(len(sc.full)):
        sc._pop(i, loud=False)
    run(sc, 4)
    assert sc.counters["waves"] == 1 and all(sc.full)


def test_the_mouse_pops_by_clicking_not_by_passing():
    sc = make_scene("bubblewrap", SIZE, cfg(), seed=1)
    ptr = Person(0, 300, 300, 34, 0.0, POINTER)
    for i in range(60):
        ptr.x = 200 + i * 8
        sc.update(DT, [ptr], i * DT)
    assert all(sc.full)
    sc.press(480, 270, 1)
    assert not all(sc.full)


# ------------------------------------------------------------------ follow-me bubbles
def test_bubbles_gather_round_someone_still_and_pop_when_they_go():
    sc = make_scene("followme", SIZE, cfg(), seed=2)
    tr = PeopleTracker()
    spot = (480, 270)
    now = run(sc, 14, lambda t: [(spot[0], spot[1], 40, 0, 0.2)], tracker=tr)
    ring = [b for b in sc.bubbles if b.owner is not None]
    assert len(ring) >= 5
    assert all(math.hypot(b.x - spot[0], b.y - spot[1]) < 220 for b in ring)
    before = sc.counters["popped"]
    run(sc, 1.5, lambda t: [(spot[0] + (t - now) * 400, spot[1], 40, 0, 0.2)], t0=now, tracker=tr)   # off they go
    assert sc.counters["popped"] - before >= len(ring) - 1
    assert not any(b.owner is not None for b in sc.bubbles)


# ------------------------------------------------------------------ colour pop
def test_colorpop_starts_its_clock_on_entry_and_always_offers_the_new_colour():
    sc = make_scene("colorpop", SIZE, cfg(), seed=3)
    initial = sc.want
    sc.update(DT, [], 3600)
    assert sc.want == initial
    for ball in sc.balls:
        ball.color = initial
    sc.stars = 2
    sc.update(DT, [], 3646)
    assert sc.want != initial and sc.stars == 2
    assert sum(b.color == sc.want for b in sc.balls) >= 3


def test_input_during_confetti_does_not_overfill_the_next_round():
    sc = make_scene("colorpop", SIZE, cfg(), seed=3)
    sc.update(DT, [], 1)
    sc._party()
    sc.mash()
    sc.splash(480, 270)
    assert not sc.balls
    sc.update(DT, [], 4)
    assert len(sc.balls) == sc.TARGET


def test_the_wanted_colour_earns_stars_and_five_make_a_party():
    sc = make_scene("colorpop", SIZE, cfg(), seed=3)
    run(sc, 1)
    want = sc.want
    other = next(b for b in sc.balls if b.color != want)
    sc.poke(other.x, other.y)
    assert sc.stars == 0 and sc.counters["popped"] == 1       # nothing wrong, just no star
    now = 1.0
    for _ in range(5):
        b = next(b for b in sc.balls if b.color == want)
        sc.poke(b.x, b.y)
        now = run(sc, 0.6, t0=now)
    assert sc.counters["rounds"] == 1 and sc.counters["found"] == 5
    run(sc, 3, t0=now)
    assert sc.want != want and sc.stars == 0 and len(sc.balls) >= 10
    assert sum(1 for b in sc.balls if b.color == sc.want) >= 3     # always some to find


# ------------------------------------------------------------------ fireflies
def test_fireflies_gather_blink_together_and_scatter():
    sc = make_scene("fireflies", SIZE, cfg(), seed=4)
    tr = PeopleTracker()
    spot = (480, 270)
    now = run(sc, 12, lambda t: [(spot[0], spot[1], 40, 0, 0.2)], tracker=tr)
    near = [f for f in sc.flies if f.owner is not None]
    assert len(near) >= 8 and all(math.hypot(f.x - spot[0], f.y - spot[1]) < 260 for f in near)
    lit = [sc._brightness(f, now) > 0.1 for f in near]
    assert all(lit) or not any(lit)           # in step: all lit, or all between blinks
    run(sc, 1.0, lambda t: [(spot[0] + (t - now) * 500, spot[1], 40, 0, 0.2)], t0=now, tracker=tr)
    assert sc.counters["scattered"] >= 5


# ------------------------------------------------------------------ paint
def test_only_a_left_drag_draws_a_continuous_line():
    sc = make_scene("paint", SIZE, cfg(), seed=5)
    sc.press(200, 300, 2)   # a short wheel click has no corresponding release
    assert sc.drawing is None and sc.counters["splats"] == 1
    sc.press(300, 300, 1)
    sc.release(350, 300, 3, 0, 0)
    assert sc.drawing == (300, 300)
    sc.release(350, 300, 1, 0, 0)
    assert sc.drawing is None


def _lit(surface):
    return (pygame.surfarray.array3d(surface).max(axis=2) > 20).mean()


def test_footprints_follow_the_walk_and_fade_away():
    sc = make_scene("paint", SIZE, cfg(), seed=5)
    now = run(sc, 4, lambda t: [(80 + t * 180, 270, 40, 0, 0.2)])
    assert sc.counters["prints"] >= 8
    arr = pygame.surfarray.array3d(sc.canvas)
    assert arr[100:700, 200:340].max() > 150          # bright paint along the path
    assert arr[:, 450:].max() < 20                    # and none far from it
    run(sc, 100, t0=now)
    assert _lit(sc.canvas) == 0                       # gone after a minute and a half


def test_standing_still_makes_one_puddle():
    sc = make_scene("paint", SIZE, cfg(), seed=5)
    run(sc, 6, lambda t: [(480, 270, 40, 0, 0.2)])
    assert sc.counters["splats"] == 1


# ------------------------------------------------------------------ lava
def test_late_entry_keeps_the_opening_stones_and_stepping_on_one_stops_its_descent():
    sc = make_scene("lava", SIZE, cfg(), seed=6)
    opening = list(sc.stones)
    now = run(sc, 5, t0=3600)
    assert sc.stones == opening and all(s.sinking is None for s in opening)
    stone = opening[0]
    stone.sink_at = now
    now = run(sc, 1, t0=now)
    assert stone.sinking is not None
    run(sc, 5, lambda t: [(stone.x, stone.y, 40, 0, 0.2)], t0=now)
    assert stone in sc.stones and stone.sinking is None and sc.counters["hops"] == 1


def test_lava_cools_under_feet_and_stones_light_up():
    sc = make_scene("lava", SIZE, cfg(), seed=6)
    run(sc, 2)
    s = sc.stones[0]
    path = lambda t: [(s.x - 260 + min(t, 3) * 87, s.y, 40, 0, 0.2)]   # walk over the lava onto a stone
    now = run(sc, 5, path)
    assert sc.counters["cooled"] >= 3 and sc.counters["hops"] >= 1
    assert sc.crusts
    run(sc, 10, t0=now)
    assert not sc.crusts                                             # it melts again


def test_a_stone_never_sinks_under_someone():
    sc = make_scene("lava", SIZE, cfg(), seed=6)
    run(sc, 2)
    s = sc.stones[0]
    s.sink_at = 2.5
    run(sc, 20, lambda t: [(s.x, s.y, 40, 0, 0.2)], t0=2)
    assert s in sc.stones and s.sinking is None
    assert len(sc.stones) >= 7


# ------------------------------------------------------------------ moles
def test_stomping_a_mole_bonks_it():
    sc = make_scene("moles", SIZE, cfg(), seed=7)
    m = sc.moles[3]
    sc._rise(m)
    run(sc, 0.5)
    run(sc, 1.0, lambda t: [(m.x, m.y, 40, 0, 0.2)], t0=0.5)
    assert sc.counters["bonks"] >= 1


def test_moles_stay_up_long_for_toddlers_and_not_under_feet():
    sc = make_scene("moles", SIZE, cfg(), seed=7)
    sc._rise(sc.moles[0])
    run(sc, 3.0)
    assert sc.moles[0].state == "up"          # still up after 3 s
    tr = PeopleTracker()
    spot = sc.moles[2]
    run(sc, 40, lambda t: [(spot.x, spot.y, 30, 0, 0.2)], t0=3, tracker=tr)
    # moles came up near the child, never right under them
    assert sc.counters["ups"] >= 10
    grown = make_scene("moles", SIZE, cfg(), seed=7)
    grown.audience = "adult"
    grown._rise(grown.moles[0])
    run(grown, 3.0)
    assert grown.moles[0].state != "up"       # grown-ups get quicker moles


def test_a_mole_turns_to_look_at_you():
    sc = make_scene("moles", SIZE, cfg(), seed=7)
    m = sc.moles[0]
    run(sc, 2, lambda t: [(m.x + 300, m.y, 40, 0, 0.2)])
    assert abs(m.face) < 0.2                  # looking right, at the person


def test_moles_dont_automatically_rise_inside_a_large_players_reach():
    sc = make_scene("moles", SIZE, cfg(), seed=7)
    sc.next_up = 0
    feet = [Person(i, m.x + sc.R * 1.21, m.y, sc.R, 0) for i, m in enumerate(sc.moles)]
    sc.update(DT, feet, 10)
    assert all(m.state == "down" for m in sc.moles)


# ------------------------------------------------------------------ all of them
def test_only_people_on_the_projection_leave_paint():
    sc = make_scene("paint", SIZE, cfg(), seed=1)
    visitors = [Person(i, 300, 270, 40, 0, cls)
                for i, cls in enumerate((0, -1, KID, ADULT, POINTER, 16, 36, TOY))]
    visitors += [Person(8, -1, 270, 40, 0, KID), Person(9, 480, SIZE[1], 40, 0, ADULT)]
    sc.update(DT, visitors, 1)
    assert set(sc.who) == {0, 1, 2, 3}


@pytest.mark.parametrize("name", ("followme", "fireflies"))
def test_toys_dont_attract_visitors_but_mouse_still_can(name):
    sc = make_scene(name, SIZE, cfg(), seed=2)
    for cls in (TOY, POINTER):
        p = Person(1, 480, 270, 40, 0, cls)
        for _ in range(420):
            sc.update(DT, [p], sc.now + DT)
        objects = sc.bubbles if name == "followme" else sc.flies
        assert any(obj.owner == p.pid for obj in objects) == (cls == POINTER)


@pytest.mark.parametrize("name", ("followme", "colorpop", "fireflies", "paint", "moles"))
def test_calm_scenes_leave_a_dark_floor_mostly_dark(name, tmp_path):
    sc = make_scene(name, SIZE, cfg("hardwood", tmp_path), seed=2)
    run(sc, 2)
    surf = pygame.Surface(SIZE)
    sc.draw(surf)
    dark = (pygame.surfarray.array3d(surf).max(axis=2) < 40).mean()
    assert dark > 0.6, f"{name}: only {dark:.0%} dark"


@pytest.mark.parametrize("name", TODDLER)
def test_survives_a_crowd_mashing_and_clicking(name):
    sc = make_scene(name, SIZE, cfg(), seed=8)
    rng = random.Random(9)
    surf = pygame.Surface(SIZE)
    tr = PeopleTracker()
    now = 0.0
    for i in range(900):
        now += DT
        pts = [(480 + 400 * math.sin(now * (0.3 + k * 0.17) + k), 270 + 230 * math.cos(now * (0.4 + k * 0.1)),
                30 + 10 * k, 0, 0.2) for k in range(5)]
        sc.update(DT, tr.update(pts, now), now)
        if i % 7 == 0:
            sc.press(rng.uniform(0, 960), rng.uniform(0, 540), rng.choice((1, 2, 3)))
            sc.splash(rng.uniform(0, 960), rng.uniform(0, 540), 0.6)
        if i % 60 == 0:
            sc.mash()
            sc.draw(surf)
    sc.draw(surf)
    # bounded: nothing piles up however long the party goes on
    for attr in ("bubbles", "balls", "flies", "crusts", "blobs", "pending", "flashes"):
        if hasattr(sc, attr):
            assert len(getattr(sc, attr)) < 200, attr


def test_sound_effects_are_made_and_play_quietly_when_there_is_no_sound():
    from koipond import sound
    sound.play("pop")                         # sound off: nothing happens, nothing breaks
    os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
    try:
        s = sound.Sound({"enabled": True, "microphone": False})
    except Exception:  # noqa: BLE001
        pytest.skip("no audio driver")
    try:
        if not s.effects:
            pytest.skip("audio unavailable here")
        for name in ("pop", "snap", "squeak", "peek", "chime", "sizzle", "twinkle", "splat", "cheer", "boing"):
            assert name in s.effects
        assert {"fireflies", "lava"} <= set(s.music)
        sound.play("snap", 0.5)
        fx = sound._toy_effects(np.random.default_rng(1))
        assert all(float(np.abs(v).max()) <= 0.35 for v in fx.values())     # none clips, none blares
    finally:
        s.close()
    assert sound._active is None


def test_the_grown_up_menu_reaches_ten_scenes_by_number():
    from koipond.inputs import AdminMenu, Keyboard
    from test_play import SIZE as PSIZE, cfg as pcfg, key, new_stats

    kb = Keyboard(PSIZE, pcfg()["input"], new_stats(), random.Random(1))
    got = [kb._command(key(0, uni=ch)) for ch in "890"]
    assert got == [("scene_index", 7), ("scene_index", 8), ("scene_index", 9)]
    text = "\n".join(AdminMenu.LINES)
    assert all(name in text for name in SCENES)


@pytest.mark.parametrize("name", SCENES)
def test_the_apps_per_frame_attributes_dont_clobber_a_scene(name):
    """The app sets scene.hands / feet / level / pointer / audience every frame (paint once kept
    its footprint pictures in .feet, and crashed on the first step)."""
    sc = make_scene(name, SIZE, cfg(), seed=3)
    tr = PeopleTracker()
    surf = pygame.Surface(SIZE)
    now = 0.0
    for i in range(150):
        now += DT
        sc.hands, sc.feet = [(300.0, 200.0)], [(400.0 + i, 300.0)]
        sc.level = 0.5 if i % 40 < 20 else 0
        sc.pointer = (480.0, 270.0)
        sc.audience = ("kid", "adult", None)[i % 3]
        sc.update(DT, tr.update([(100 + i * 5, 270, 40, 0, 0.2)], now), now)
        sc.toast = None
    sc.draw(surf)
