"""No scene may flash more than three times a second (photosensitive seizures: WCAG 2.3.1)."""
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import flashcheck  # noqa: E402

from koipond.scenes import EXTRA, SCENES  # noqa: E402


def _count(levels, fps=30, red=False):
    c = flashcheck.FlashCounter(fps)
    for v in levels:
        img = np.zeros((130, 130, 3), np.uint8)
        if red:
            img[..., 0] = v
        else:
            img[...] = v
        c.add(*flashcheck.patches(img))
    return c.worst


def test_the_counter_counts_flashes_like_the_rule_says():
    assert _count([255 if (i // 3) % 2 else 0 for i in range(90)]) == 5          # 5 Hz black/white
    assert _count([255 if (i // 8) % 2 else 0 for i in range(120)]) <= 2         # under 2 Hz
    assert _count([int(255 * i / 90) for i in range(91)]) == 0                    # a slow fade
    assert _count([255 if i % 2 else 235 for i in range(60)]) == 0                # flicker, but never dark
    assert _count([255 if (i // 4) % 2 else 40 for i in range(90)], red=True) == 4   # saturated red, 4 Hz


def test_red_wavering_around_saturated_is_not_a_flash():
    # the lava scene's dim orange: its share of red goes either side of 0.8 as blobs drift, but
    # its colour hardly changes (a real case that made the scene look like it flashed 4 times a second)
    c = flashcheck.FlashCounter(30)
    for i in range(90):
        img = np.zeros((130, 130, 3), np.uint8)
        img[...] = (103, 37, 8) if (i // 3) % 2 else (101, 34, 5)
        c.add(*flashcheck.patches(img))
    assert c.worst == 0


def test_from_saturated_red_to_grey_still_counts():
    c = flashcheck.FlashCounter(30)
    for i in range(90):
        img = np.zeros((130, 130, 3), np.uint8)
        img[...] = (255, 0, 0) if (i // 3) % 2 else (60, 60, 60)   # 5 Hz, only one end saturated
        c.add(*flashcheck.patches(img))
    assert c.worst >= 4


def test_a_small_flash_doesnt_count_but_a_big_one_does():
    c = flashcheck.FlashCounter(30)
    for i in range(90):
        img = np.zeros((260, 260, 3), np.uint8)
        if (i // 3) % 2:
            img[0:4, 0:4] = 255           # a few pixels: far less than a patch
        c.add(*flashcheck.patches(img))
    assert c.worst == 0


# (fixed seeds, so a failure happens every time: 15 and 20 made the learning game's head-shake
# flash red before 2.11.7)
@pytest.mark.parametrize("seed", [15, 20])
@pytest.mark.parametrize("name", SCENES + EXTRA)
def test_every_scene_with_visitors_and_key_mashing(name, seed):
    c = flashcheck.check_scene(name, seconds=10.0, fps=30, size=(480, 270), seed=seed)
    assert c.ok, f"{name} (seed {seed}): {c.worst} flashes in one second at {c.worst_at}"
