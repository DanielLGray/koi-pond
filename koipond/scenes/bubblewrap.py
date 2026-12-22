"""Bubble wrap: the whole floor is a sheet of bubble wrap. Stomp to pop the cells, snap!

Walking leaves a popped path. Popped cells puff back up after half a minute or so, and when most of
the sheet is flat a fresh wave sweeps across and fills it all again. Nothing to win or lose: just
popping.
"""
from __future__ import annotations

import math

import pygame

from .common import TAU, Particles, Scene, lw, mix
from .toys import Bins, Sounds, walkers

PITCH = 50.0        # cell centre to centre, at 960x540
RADIUS = 21.0
GROW = 0.45         # seconds for a cell to puff back up
REFILL = (25.0, 45.0)


class BubbleWrap(Scene):
    name = "bubblewrap"
    title = "Bubble wrap"

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        u = self.unit
        self.pitch, self.r = PITCH * u, RADIUS * u
        self.sounds = Sounds()
        self.drops = Particles()
        self.flashes = []           # [x, y, age]
        self.pending = []           # [when, cell]: popping cascades (a big stomp, a mash)
        self.wave_at = -1e9
        self.counters = {"popped": 0, "refills": 0, "waves": 0}

        # A hexagonal sheet of cells, a little margin all round
        self.xs, self.ys = [], []
        dy = self.pitch * math.sqrt(3) / 2
        m = self.pitch * 0.55
        row = 0
        y = m
        while y < self.h - m * 0.6:
            x = m + (self.pitch / 2 if row % 2 else 0.0)
            while x < self.w - m * 0.6:
                self.xs.append(x)
                self.ys.append(y)
                x += self.pitch
            y += dy
            row += 1
        n = len(self.xs)
        self.full = [True] * n
        self.refill_at = [0.0] * n
        self.grow_from = [-1.0] * n       # when a cell started puffing back up (-1: not growing)
        self.bins = Bins(self.pitch * 1.5)
        for i in range(n):
            self.bins.add(i, self.xs[i], self.ys[i])

        bright = 1.25 if self.outline else 1.0
        self.base = pygame.Surface(size)
        self.base.fill((0, 0, 0) if self.minimal else (14, 20, 30))
        self.sprite_full = self._cell(True, bright)
        self.sprite_flat = self._cell(False, bright)
        self.grow_sprites = [pygame.transform.smoothscale(
            self.sprite_full, (max(2, int(self.sprite_full.get_width() * k)),) * 2)
            for k in (0.35, 0.55, 0.75, 0.9, 1.08)]
        self.sheet = self.base.copy()
        for i in range(n):
            self._paint(i)

    # ------------------------------------------------------------------ looks
    def _cell(self, full, bright):
        r = self.r
        size = int(2 * r + 6)
        c = size / 2
        s = pygame.Surface((size, size), pygame.SRCALPHA)
        if full:
            body = mix((0, 0, 0), (70, 125, 190), min(1.0, 0.85 * bright))
            pygame.draw.circle(s, body + (255,), (c, c), r)
            pygame.draw.circle(s, mix(body, (150, 200, 255), 0.6) + (255,), (c, c), r * 0.72)
            pygame.draw.circle(s, mix((0, 0, 0), (190, 225, 255), min(1.0, 0.9 * bright)) + (255,), (c, c), r,
                               lw(self, 2.2))
            pygame.draw.ellipse(s, (255, 255, 255, 235), (c - r * 0.55, c - r * 0.62, r * 0.55, r * 0.38))
            pygame.draw.circle(s, (255, 255, 255, 140), (c + r * 0.42, c + r * 0.38), max(1.5, r * 0.1))
        else:
            ring = mix((0, 0, 0), (60, 85, 115), bright)
            pygame.draw.circle(s, ring + (255,), (c, c), r * 0.92, max(1, lw(self, 1.2)))
            for a in (0.4, 2.3, 4.2):      # a few crinkles in the flattened plastic
                x0, y0 = c + math.cos(a) * r * 0.2, c + math.sin(a) * r * 0.2
                pygame.draw.line(s, ring + (255,), (x0, y0), (c + math.cos(a + 0.5) * r * 0.75,
                                                              c + math.sin(a + 0.5) * r * 0.75), max(1, lw(self, 0.8)))
        return s

    def _paint(self, i):
        """Redraw one cell on the sheet (the sheet is blitted whole each frame: one blit, not 300)."""
        spr = self.sprite_full if self.full[i] else self.sprite_flat
        rect = spr.get_rect(center=(int(self.xs[i]), int(self.ys[i])))
        self.sheet.blit(self.base, rect, rect)
        self.sheet.blit(spr, rect)

    # ------------------------------------------------------------------ popping
    def _pop(self, i, loud=True):
        if not self.full[i]:
            return False
        self.full[i] = False
        self.grow_from[i] = -1.0
        self.refill_at[i] = self.now + self.rng.uniform(*REFILL)
        self._paint(i)
        x, y = self.xs[i], self.ys[i]
        self.flashes.append([x, y, 0.0])
        for _ in range(5):
            a = self.rng.uniform(0, TAU)
            sp = self.rng.uniform(60, 140) * self.unit
            self.drops.add(x, y, math.cos(a) * sp, math.sin(a) * sp, 0.25, 2.5 * self.unit, 0.5,
                           (225, 240, 255), (0, 0, 0), drag=4.0)
        if loud:
            self.sounds.play("snap", 0.9, gap=0.045)
        self.count("popped")
        return True

    def _pop_near(self, x, y, r, cascade=False):
        hits = [i for i in self.bins.near(x, y, r + self.r)
                if self.full[i] and math.hypot(self.xs[i] - x, self.ys[i] - y) < r]
        if cascade:     # from the middle outward, a few hundredths of a second apart: a crackle
            for i in hits:
                d = math.hypot(self.xs[i] - x, self.ys[i] - y)
                self.pending.append([self.now + d / (900 * self.unit), i])
        else:
            for i in hits:
                self._pop(i)
        return len(hits)

    def _refill(self, i):
        if not self.full[i] and self.grow_from[i] < 0:
            self.grow_from[i] = self.now

    # ------------------------------------------------------------------ input
    def poke(self, x, y):
        self._pop_near(x, y, 30 * self.unit) or self._pop_near(x, y, 60 * self.unit)

    def press(self, x, y, button):
        if button == 3:
            self._pop_near(x, y, 95 * self.unit, cascade=True)     # a big stomp
        elif button == 2:
            for i in self.bins.near(x, y, 110 * self.unit):
                if math.hypot(self.xs[i] - x, self.ys[i] - y) < 110 * self.unit:
                    self._refill(i)
        else:
            self.poke(x, y)
        self.count("clicks")

    def scroll(self, x, y, dy):
        """The wheel blows air back in."""
        for i in self.bins.near(x, y, 80 * self.unit):
            if math.hypot(self.xs[i] - x, self.ys[i] - y) < 80 * self.unit:
                self._refill(i)

    def splash(self, x, y, strength=0.6):
        self._pop_near(x, y, 45 * self.unit)

    def mash(self):
        x, y = self.rng.uniform(0.2, 0.8) * self.w, self.rng.uniform(0.2, 0.8) * self.h
        self._pop_near(x, y, 150 * self.unit, cascade=True)
        self.count("mashes")

    # ------------------------------------------------------------------ simulation
    def update(self, dt, people, now):
        self.now = now
        u = self.unit
        for p in walkers(self, people):     # feet pop whatever they land on
            self._pop_near(p.x, p.y, max(26 * u, p.r * 0.75))
        if self.pending:
            due = [e for e in self.pending if e[0] <= now]
            self.pending = [e for e in self.pending if e[0] > now]
            for _, i in due:
                self._pop(i)
        n = len(self.full)
        full = sum(self.full)
        if full < 0.25 * n and now - self.wave_at > 10:
            # Most of the sheet is flat: a fresh wave of bubbles sweeps across the floor
            self.wave_at = now
            self.count("waves")
            self.sounds.play("cheer", 0.8, gap=2.0)
            side = self.rng.choice("lrtb")
            for i in range(n):
                if not self.full[i]:
                    d = {"l": self.xs[i], "r": self.w - self.xs[i], "t": self.ys[i], "b": self.h - self.ys[i]}[side]
                    self.refill_at[i] = now + 0.2 + d / (600 * u)
        for i in range(n):
            if not self.full[i]:
                if self.grow_from[i] < 0 and now >= self.refill_at[i]:
                    self.grow_from[i] = now
                if self.grow_from[i] >= 0 and now - self.grow_from[i] >= GROW:
                    self.full[i] = True
                    self.grow_from[i] = -1.0
                    self._paint(i)
                    self.count("refills")
        for f in self.flashes:
            f[2] += dt
        self.flashes = [f for f in self.flashes if f[2] < 0.25]
        self.drops.update(dt)

    # ------------------------------------------------------------------ drawing
    def draw(self, surf):
        surf.blit(self.sheet, (0, 0))
        for i, g in enumerate(self.grow_from):
            if g >= 0:
                k = min(len(self.grow_sprites) - 1, int((self.now - g) / GROW * len(self.grow_sprites)))
                spr = self.grow_sprites[k]
                surf.blit(spr, spr.get_rect(center=(int(self.xs[i]), int(self.ys[i]))))
        for x, y, age in self.flashes:
            f = age / 0.25
            pygame.draw.circle(surf, mix((0, 0, 0), (240, 248, 255), 1 - f), (x, y), self.r * (1 + 0.7 * f),
                               max(1, lw(self, 3 * (1 - f))))
        self.drops.draw(surf)

    # ------------------------------------------------------------------ interface
    def self_motion_near(self, x, y):
        return any((fx - x) ** 2 + (fy - y) ** 2 < (self.r * 2) ** 2 for fx, fy, _ in self.flashes)

    def gauges(self):
        return {"full": round(sum(self.full) / max(1, len(self.full)), 3)}

    def state(self):
        return {"cells": len(self.full), "full": sum(self.full)}
