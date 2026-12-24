#!/usr/bin/env python3
"""Photosensitive-seizure check for the pond's scenes (WCAG 2.3.1-style general and red flash).

Some children (and grown-ups) can have a seizure from light that flashes more than three times a
second. The web's accessibility rules count a "flash" as a pair of opposite changes in brightness
of at least 10% of full white, the darker of the two under 80%, over an area of at least a quarter
of the central 10 degrees of vision; saturated red counts by its own, stricter measure.

On a floor seen from standing height, a quarter of the central 10 degrees is about 0.6% of a
2 m picture, so the picture is split into a 13 x 13 grid of patches and each one is checked:
no patch may make more than 3 flashes in any one second.

    python3 tools/flashcheck.py [scene ...] [--seconds 20]      (every scene by default)

tests/test_flash_safety.py runs it on every scene with pretend visitors and key mashing.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import numpy as np

GRID = 13
STEP = 0.10          # a change of 10% of full white
DARK = 0.80          # ...with the darker state under 80%
MAX_FLASHES = 3      # in any one second


def _linear_lut():
    c = np.arange(256, dtype=np.float32) / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4).astype(np.float32)


_LUT = _linear_lut()


def patches(rgb, grid=GRID):
    """Per-patch (relative luminance, red measure, saturated red) of an (W, H, 3) uint8 frame, each
    (grid, grid). Relative luminance as WCAG defines it; red measure = (R - G - B) * 320 (at least
    0); saturated: R / (R + G + B) >= 0.8. A red change counts when either end is saturated - the
    measure itself is kept either side of 0.8, or a patch whose colour hardly changes but whose
    share of red wavers around 0.8 would look like a flash."""
    w, h = rgb.shape[0] // grid * grid, rgb.shape[1] // grid * grid
    lin = _LUT[rgb[:w, :h]]
    lum = (0.2126 * lin[..., 0] + 0.7152 * lin[..., 1] + 0.0722 * lin[..., 2])
    lum = lum.reshape(grid, w // grid, grid, h // grid).mean(axis=(1, 3))
    r, g, b = (lin[..., i].reshape(grid, w // grid, grid, h // grid).mean(axis=(1, 3)) for i in range(3))
    total = r + g + b
    sat = (total > 1e-6) & (r / np.maximum(total, 1e-6) >= 0.8)
    return lum, np.maximum(0.0, (r - g - b) * 320.0), sat


class FlashCounter:
    """Counts flashes per patch as frames come in (fps known)."""

    def __init__(self, fps, grid=GRID):
        self.fps, self.grid = fps, grid
        self.ext = None              # the last extreme per patch
        self.dir = None              # +1 rising / -1 falling / 0 not yet known
        self.red_ext = None
        self.red_dir = None
        self.red_sat = None          # whether the red's last extreme was saturated
        self.times = [[[] for _ in range(grid)] for _ in range(grid)]
        self.frame = 0
        self.worst = 0               # most flashes in any one second, any patch
        self.worst_at = None

    @staticmethod
    def _track(v, ext, d, step, gate):
        """One frame of transition counting, on arrays: (transitions, new extremes, new directions).
        A transition is a change of at least `step` from the last extreme, the opposite way to the
        last one (or the first change at all), where `gate` allows; while it keeps going the same way
        the extreme follows."""
        rise = v - ext >= step
        fall = ext - v >= step
        trans = (((d <= 0) & rise) | ((d >= 0) & fall)) & gate
        new_d = np.where(trans, np.where(rise, 1, -1), d).astype(np.int8)
        follow = ((d > 0) & (v > ext)) | ((d < 0) & (v < ext))
        return trans, np.where(trans | follow, v, ext), new_d

    def add(self, lum, red, sat=None):
        sat = red > 0 if sat is None else sat
        if self.ext is None:
            self.ext, self.dir = lum.copy(), np.zeros_like(lum, dtype=np.int8)
            self.red_ext, self.red_dir, self.red_sat = red.copy(), np.zeros_like(red, dtype=np.int8), sat.copy()
            self.frame += 1
            return
        t1, self.ext, self.dir = self._track(lum, self.ext, self.dir, STEP, np.minimum(lum, self.ext) < DARK)
        old_ext = self.red_ext
        t2, self.red_ext, self.red_dir = self._track(red, self.red_ext, self.red_dir, 20.0, sat | self.red_sat)
        self.red_sat = np.where(self.red_ext != old_ext, sat, self.red_sat)
        now = self.frame / self.fps
        for i, j in zip(*np.nonzero(t1 | t2)):
            ts = self.times[i][j]
            ts.append(now)
            while ts and now - ts[0] >= 1.0:
                ts.pop(0)
            flashes = len(ts) // 2
            if flashes > self.worst:
                self.worst, self.worst_at = flashes, (now, int(i), int(j))
        self.frame += 1

    @property
    def ok(self):
        return self.worst <= MAX_FLASHES


def check_scene(name, seconds=20.0, fps=30, size=(480, 270), mash=True, seed=1):
    """Run a scene headless with pretend visitors (and key mashing) and count its flashes."""
    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
    import random
    import tempfile
    import types

    import pygame
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from koipond import app
    from koipond.display import Display

    counter = FlashCounter(fps)
    real_present = Display.present

    def present(self):
        counter.add(*patches(pygame.surfarray.pixels3d(self.canvas).copy()))
        real_present(self)
    rng = random.Random(seed)
    real_get = pygame.event.get

    def get(*a, **k):
        out = list(real_get(*a, **k))
        if mash and rng.random() < 0.15:      # a toddler at the keyboard
            sc = rng.choice((4, 5, 6, 7, 30, 31, 44))
            out.append(pygame.event.Event(pygame.KEYDOWN, key=0, scancode=sc, unicode="", mod=0))
        return out
    conf = Path(tempfile.mkdtemp()) / "config.toml"
    conf.write_text(f'[display]\nwidth = {size[0]}\nheight = {size[1]}\nflip_x = false\nflip_y = false\n'
                    '[rest]\nnight = ""\nafter_minutes = 0\n[weather]\nenabled = false\n'
                    f'[pond]\nseed = {int(seed)}\n')    # (the same visitors each time: a failure can be re-run)
    os.environ["STATE_DIRECTORY"] = str(conf.parent)
    Display.present, pygame.event.get = present, get
    try:
        app.run(types.SimpleNamespace(config=str(conf), windowed=False, no_camera=True, demo=True, debug=False,
                                      no_log=True, fps=fps, frames=int(seconds * fps), screenshot=None, scene=name))
    finally:
        Display.present, pygame.event.get = real_present, real_get
    return counter


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("scenes", nargs="*")
    ap.add_argument("--seconds", type=float, default=20.0)
    a = ap.parse_args(argv)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from koipond.scenes import EXTRA, SCENES
    bad = 0
    for name in a.scenes or (*SCENES, *EXTRA):
        c = check_scene(name, a.seconds)
        where = "" if c.worst_at is None else f" (at {c.worst_at[0]:.1f} s, patch {c.worst_at[1:]})"
        print(f"{name:12s} {'ok  ' if c.ok else 'FAIL'} most flashes in a second: {c.worst}{where}")
        bad += not c.ok
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
