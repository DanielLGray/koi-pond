"""Fireflies: a dark summer meadow full of blinking lights.

They wander and blink, each in its own time. Stand still and they drift over to you, hover close,
and start blinking together (real fireflies do that). Run, and they scatter in a flurry of flashes.
"""
from __future__ import annotations

import math

import numpy as np
import pygame

from .common import TAU, Scene, noise, to_surface
from .toys import Sounds, glow, speed, still_for, walkers

COLOR = (190, 255, 80)
LEVELS = 8
FLASH = 0.55           # seconds a blink lasts
SYNC_PERIOD = 2.4      # fireflies round a still person blink together, every this many seconds
CALM_S = 1.5
RUN = 150.0            # px/s at 960x540: faster than this scatters them


class Fly:
    __slots__ = ("x", "y", "vx", "vy", "phase", "period", "owner", "hover", "wander", "boost")

    def __init__(self, x, y, phase, period, wander):
        self.x, self.y, self.vx, self.vy = x, y, 0.0, 0.0
        self.phase, self.period, self.wander = phase, period, wander
        self.owner = None      # pid of the still person it hovers round
        self.hover = (0.0, 0.0)
        self.boost = 0.0       # flash fast for a while (scattered)


class Fireflies(Scene):
    name = "fireflies"
    title = "Fireflies"
    COUNT = 45
    MAX = 70

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        u = self.unit
        self.glows = glow(32 * u, COLOR, LEVELS)
        self.bg = self._meadow()
        self.flies = []
        self.sounds = Sounds()
        self.counters = {"gathered": 0, "scattered": 0, "released": 0}
        for _ in range(self.COUNT):
            self._add(self.rng.uniform(0.05, 0.95) * self.w, self.rng.uniform(0.05, 0.95) * self.h)

    def _meadow(self):
        """Night: almost black, with grass tufts round the edges (very dim on a dark floor)."""
        rng = np.random.default_rng(self.rng.randrange(1 << 30))
        h, w = self.h, self.w
        img = np.zeros((h, w, 3), np.float32)
        img[:] = (4, 6, 14)
        img *= (0.7 + 0.6 * noise(w, h, 5, rng))[..., None]
        surf = to_surface(img * (0.25 if self.minimal else 1.0))
        k = 0.35 if self.minimal else 1.0
        grass = (int(18 * k), int(46 * k), int(20 * k))
        u = self.unit
        for _ in range(int(140 * (w + h) / 1500)):
            side = rng.integers(4)
            t = rng.random()
            x, y = ((t * w, 0), (t * w, h), (0, t * h), (w, t * h))[side]
            nx, ny = ((0, 1), (0, -1), (1, 0), (-1, 0))[side]
            for _ in range(5):
                ln = rng.uniform(15, 45) * u
                bend = rng.uniform(-0.6, 0.6)
                ex, ey = x + (nx + ny * bend) * ln, y + (ny + nx * bend) * ln
                pygame.draw.line(surf, grass, (x + rng.uniform(-6, 6) * u, y), (ex, ey), max(1, int(2 * u)))
        return surf

    def _add(self, x, y):
        f = Fly(x, y, self.rng.uniform(0, 4), self.rng.uniform(2.2, 4.2), self.rng.uniform(0, TAU))
        self.flies.append(f)
        return f

    def _brightness(self, f, now):
        if f.owner is not None:
            t = (now + f.phase) % SYNC_PERIOD
        else:
            t = (now + f.phase) % (0.5 if f.boost > 0 else f.period)
        return math.sin(math.pi * t / FLASH) if t < FLASH else 0.0

    # ------------------------------------------------------------------ input
    def poke(self, x, y):
        """Let a handful out of a jar."""
        for _ in range(6):
            if len(self.flies) >= self.MAX:
                break
            f = self._add(x, y)
            a = self.rng.uniform(0, TAU)
            f.vx, f.vy = math.cos(a) * 90 * self.unit, math.sin(a) * 90 * self.unit
            f.phase = -self.now % f.period        # (so they light up straight away)
        self.count("released")
        self.sounds.play("twinkle", 0.7, gap=0.3)

    def splash(self, x, y, strength=0.6):
        near = min(self.flies, key=lambda f: (f.x - x) ** 2 + (f.y - y) ** 2, default=None)
        if near is not None:
            near.boost = 1.0
            near.phase = -self.now % 0.5

    def hear(self, kind, value):
        """Singing lights fireflies up: low notes on the left, high on the right."""
        if kind != "voice":
            return super().hear(kind, value)
        from .common import pitch_place
        x = self.w * (0.1 + 0.8 * pitch_place(value[0]))
        near = sorted(self.flies, key=lambda f: abs(f.x - x))[:2 + int(3 * value[1])]
        for f in near:
            if f.boost <= 0:
                f.boost = 0.8
                f.phase = -self.now % 0.5
        if near:
            self.count("sung")

    def mash(self):
        """Every firefly flashes at once."""
        for f in self.flies:
            f.boost = 1.5
            f.phase = -self.now % 0.5
        self.sounds.play("twinkle", 1.0, gap=0.5)
        self.count("mashes")

    # ------------------------------------------------------------------ simulation
    def update(self, dt, people, now):
        self.now = now
        u = self.unit
        people = walkers(self, people, include_pointer=True)
        here = {p.pid: p for p in people}
        calm = [p for p in people if still_for(p, now) >= CALM_S and speed(p) < 60 * u]
        runners = [p for p in people if speed(p) > RUN * u]
        crowd = {}
        for f in self.flies:
            if f.owner is not None:
                crowd[f.owner] = crowd.get(f.owner, 0) + 1
        for f in self.flies:
            f.boost = max(0.0, f.boost - dt)
            if f.owner is not None and (f.owner not in here or still_for(here[f.owner], now) < CALM_S):
                f.owner = None
            # Running scatters them
            for p in runners:
                dx, dy = f.x - p.x, f.y - p.y
                d = math.hypot(dx, dy) or 1.0
                if d < 230 * u:
                    f.owner = None
                    if f.boost <= 0:
                        self.count("scattered")
                    f.boost = 1.2
                    f.vx += dx / d * 600 * u * dt
                    f.vy += dy / d * 600 * u * dt
            if f.owner is None and f.boost <= 0:
                for p in calm:
                    if crowd.get(p.pid, 0) < 15 and math.hypot(p.x - f.x, p.y - f.y) < 520 * u:
                        f.owner = p.pid
                        a = self.rng.uniform(0, TAU)
                        rr = p.r + self.rng.uniform(25, 95) * u
                        f.hover = (math.cos(a) * rr, math.sin(a) * rr)
                        crowd[p.pid] = crowd.get(p.pid, 0) + 1
                        self.count("gathered")
                        break
            if f.owner is not None:
                p = here[f.owner]
                # fall into step: every gathered firefly's blink drifts toward the same beat
                d = ((-f.phase + SYNC_PERIOD / 2) % SYNC_PERIOD) - SYNC_PERIOD / 2
                f.phase += d * min(1.0, dt * 0.8)
                tx, ty = p.x + f.hover[0], p.y + f.hover[1]
                f.wander += dt * 1.3
                tx += math.cos(f.wander) * 10 * u
                ty += math.sin(f.wander * 1.3) * 10 * u
                k = min(1.0, dt * 1.5)
                f.vx += ((tx - f.x) * 0.9 - f.vx) * k
                f.vy += ((ty - f.y) * 0.9 - f.vy) * k
            else:
                f.wander += dt * 0.6 * math.sin(f.phase + now * 0.1)
                k = min(1.0, dt * 0.8)
                f.vx += (math.cos(f.wander) * 22 * u - f.vx) * k
                f.vy += (math.sin(f.wander) * 22 * u - f.vy) * k
            f.x += f.vx * dt
            f.y += f.vy * dt
            m = 0.05 * min(self.w, self.h)
            if f.x < m:
                f.vx += 30 * u * dt
                f.wander = 0.0
            elif f.x > self.w - m:
                f.vx -= 30 * u * dt
                f.wander = math.pi
            if f.y < m:
                f.vy += 30 * u * dt
                f.wander = math.pi / 2
            elif f.y > self.h - m:
                f.vy -= 30 * u * dt
                f.wander = -math.pi / 2
        if len(self.flies) > self.COUNT and self.rng.random() < dt * 0.2:   # released extras fly off
            self.flies.pop(0)
        # A quiet twinkle when a gathered group lights up together
        if crowd and (now % SYNC_PERIOD) < 0.05:
            self.sounds.play("twinkle", 0.4, gap=SYNC_PERIOD * 0.8)

    # ------------------------------------------------------------------ drawing
    def draw(self, surf):
        surf.blit(self.bg, (0, 0))
        now = self.now
        gw = self.glows[0].get_width() / 2
        for f in self.flies:
            # Between blinks a faint glow, a little stronger round someone standing still: a toddler
            # who waited for them should still see them there
            low = 0.26 if f.owner is not None else 0.13
            b = max(low, self._brightness(f, now))
            g = self.glows[min(LEVELS - 1, int(b * LEVELS))]
            surf.blit(g, (f.x - gw, f.y - gw), special_flags=pygame.BLEND_ADD)

    # ------------------------------------------------------------------ interface
    def self_motion_near(self, x, y):
        r2 = (40 * self.unit) ** 2
        return any((f.x - x) ** 2 + (f.y - y) ** 2 < r2 for f in self.flies if self._brightness(f, self.now) > 0.3)

    def gauges(self):
        return {"flies": len(self.flies), "gathered": sum(1 for f in self.flies if f.owner is not None)}

    def state(self):
        return {"flies": [[round(f.x), round(f.y), f.owner] for f in self.flies]}
