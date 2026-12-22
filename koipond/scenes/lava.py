"""Floor is lava (the toddler version: nothing to lose).

Glowing lava covers the floor, with big stepping stones dotted about. Hop onto a stone and it
lights up with a chime. Step on the lava and it cools to black rock under your feet with a hiss
(you're the hero who cools the lava), then slowly melts again. Now and then a stone sinks and a
new one rises somewhere else - but never one with someone standing on it.
"""
from __future__ import annotations

import math

import numpy as np
import pygame

from .common import TAU, Particles, Scene, lw, mix, noise, to_surface
from .toys import Sounds, star, walkers

STONE_R = 54.0        # at 960x540: big enough for two small feet
STONES = 7
CRUST_S = (5.0, 3.0)  # cooled rock stays this long, then melts over this long
RISE, SINK = 1.4, 3.0


class Stone:
    __slots__ = ("x", "y", "r", "born", "sink_at", "sinking", "on", "off", "lit", "seed")

    def __init__(self, x, y, r, born, life, seed):
        self.x, self.y, self.r = x, y, r
        self.born, self.sink_at = born, born + life
        self.sinking = None     # when it started to sink
        self.on = set()         # pids standing on it
        self.off = {}           # pid -> when they stepped off (a wobble at the edge isn't a new hop)
        self.lit = -1e9         # when someone last hopped on
        self.seed = seed


class Lava(Scene):
    name = "lava"
    title = "Floor is lava"

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        u = self.unit
        self.R = STONE_R * u
        self.margin = int(24 * u)
        self.lava = self._lava()
        self.stone_img = self._stone(False)
        self.stone_lit = self._stone(True)
        self.crust_img = self._crust()
        self._crust_cache = {}
        self.crusts = []          # [x, y, r, born]
        self.trail = {}           # pid -> (x, y, when) of their last cooled spot
        self.stones = []
        self.started = False
        self.blobs = []           # lava bubbles: [x, y, r, born]
        self.bits = Particles()
        self.sounds = Sounds()
        self.counters = {"hops": 0, "cooled": 0, "risen": 0}
        for _ in range(STONES):
            self._raise(at=-RISE)

    # ------------------------------------------------------------------ looks
    def _lava(self):
        """Glowing lava with brighter veins, a little bigger than the floor so it can drift."""
        rng = np.random.default_rng(self.rng.randrange(1 << 30))
        m = self.margin
        w, h = self.w + 2 * m, self.h + 2 * m
        a = noise(w, h, 6, rng)
        b = noise(w, h, 14, rng)
        v = np.clip(0.65 * a + 0.35 * b, 0, 1)
        vein = np.clip(1.0 - np.abs(v - 0.5) * 7.0, 0, 1) ** 2      # bright threads where the noise crosses 0.5
        dark = np.array([90, 12, 0], np.float32)
        mid = np.array([235, 80, 5], np.float32)
        hot = np.array([255, 215, 90], np.float32)
        img = dark * (1 - v[..., None]) + mid * v[..., None]
        img = img * (1 - vein[..., None]) + hot * vein[..., None]
        img *= 0.55 if self.minimal else 0.8     # a lot of light: keep the room bearable
        return to_surface(img)

    def _stone(self, lit):
        r = self.R
        size = int(2 * r * 1.5)
        c = size / 2
        s = pygame.Surface((size, size), pygame.SRCALPHA)
        rng = np.random.default_rng(7)
        if lit:
            for i in range(10, 0, -1):          # a golden halo
                f = i / 10
                pygame.draw.circle(s, (255, 220, 90, int(90 * (1 - f))), (c, c), r * (1 + 0.45 * f))
        else:
            pygame.draw.circle(s, (255, 120, 20, 70), (c, c), r * 1.12)      # heat round the rim
        base = (95, 88, 82) if lit else (70, 64, 60)
        pygame.draw.circle(s, base + (255,), (c, c), r)
        pygame.draw.circle(s, mix(base, (200, 195, 185), 0.5) + (255,), (c - r * 0.12, c - r * 0.14), r * 0.78)
        for _ in range(9):
            a, d = rng.uniform(0, TAU), rng.uniform(0, 0.7) * r
            pygame.draw.circle(s, mix(base, (30, 28, 26), 0.5) + (255,), (c + math.cos(a) * d, c + math.sin(a) * d),
                               rng.uniform(0.05, 0.11) * r)
        rim = (255, 235, 150) if lit else ((235, 225, 210) if self.outline else (150, 140, 130))
        pygame.draw.circle(s, rim + (255,), (c, c), r, lw(self, 2.5))
        return s

    def _crust(self):
        """Cooled lava: dark rock with glowing cracks round the edge."""
        r = 64
        size = 2 * r + 4
        c = size / 2
        s = pygame.Surface((size, size), pygame.SRCALPHA)
        rng = np.random.default_rng(3)
        pygame.draw.circle(s, (120, 40, 5, 255), (c, c), r)
        pygame.draw.circle(s, (34, 26, 24, 255), (c, c), r * 0.9)
        for _ in range(7):
            a = rng.uniform(0, TAU)
            pts = [(c + math.cos(a) * r * 0.15, c + math.sin(a) * r * 0.15)]
            for k in range(1, 4):
                a += rng.uniform(-0.5, 0.5)
                pts.append((c + math.cos(a) * r * 0.3 * k, c + math.sin(a) * r * 0.3 * k))
            pygame.draw.lines(s, (200, 70, 10, 255), False, pts, 2)
        return s

    def _crust_sprite(self, size, k):
        """Cooled rock at a size and fade, from a cache (sizes in steps of 6 px, 6 fade levels):
        scaling a sprite for each of up to 120 patches every frame would cost the Pi milliseconds."""
        key = (max(6, int(size // 6) * 6), min(5, int(k * 6)))
        img = self._crust_cache.get(key)
        if img is None:
            img = pygame.transform.smoothscale(self.crust_img, (key[0], key[0]))
            if key[1] < 5:
                img.set_alpha(int(255 * (key[1] + 0.5) / 6))
            self._crust_cache[key] = img
        return img

    # ------------------------------------------------------------------ stones
    def _raise(self, at=None):
        rng = self.rng
        u = self.unit
        for _ in range(40):
            x = rng.uniform(0.1, 0.9) * self.w
            y = rng.uniform(0.14, 0.86) * self.h
            if all(math.hypot(s.x - x, s.y - y) > 2.7 * self.R for s in self.stones):
                break
        else:
            return None
        born = self.now if at is None else at
        s = Stone(x, y, self.R, born, rng.uniform(25, 50), rng.randrange(1 << 20))
        self.stones.append(s)
        if at is None:
            self.count("risen")
            self.sounds.play("boing", 0.6, gap=0.5)
            for _ in range(12):
                a = rng.uniform(0, TAU)
                sp = rng.uniform(60, 160) * u
                self.bits.add(x + math.cos(a) * self.R, y + math.sin(a) * self.R, math.cos(a) * sp,
                              math.sin(a) * sp, 0.5, 4 * u, 1.0, (255, 170, 40), (0, 0, 0), drag=2.5)
        return s

    def _stone_at(self, x, y):
        for s in self.stones:
            if s.sinking is None and math.hypot(s.x - x, s.y - y) < s.r * 1.05:
                return s
        return None

    def _hop(self, s):
        s.lit = self.now
        self.count("hops")
        self.sounds.play("chime", 0.9, gap=0.15)
        for k in range(10):
            a = k * TAU / 10 + self.rng.uniform(-0.2, 0.2)
            sp = self.rng.uniform(80, 150) * self.unit
            self.bits.add(s.x + math.cos(a) * s.r, s.y + math.sin(a) * s.r, math.cos(a) * sp, math.sin(a) * sp,
                          0.6, 4 * self.unit, 1.0, (255, 235, 140), (0, 0, 0), drag=2.0)

    def _cool(self, x, y, r):
        """Lava cools to rock under someone's feet: hiss, steam."""
        self.crusts.append([x, y, r, self.now])
        if len(self.crusts) > 120:
            self.crusts.pop(0)
        self.sounds.play("sizzle", 0.8, gap=0.35)
        self.count("cooled")
        for _ in range(4):
            sp = self.rng.uniform(20, 60) * self.unit
            a = self.rng.uniform(0, TAU)
            self.bits.add(x + math.cos(a) * r * 0.6, y + math.sin(a) * r * 0.6, math.cos(a) * sp, math.sin(a) * sp,
                          0.6, 7 * self.unit, 0.5, (235, 235, 230), (120, 60, 30), drag=1.0)   # steam

    # ------------------------------------------------------------------ input
    def poke(self, x, y):
        s = self._stone_at(x, y)
        if s:
            self._hop(s)
        else:
            self._cool(x, y, 40 * self.unit)

    def splash(self, x, y, strength=0.6):
        self.poke(x, y)

    def mash(self):
        """A lava fountain, and a new stone pops up."""
        x, y = self.rng.uniform(0.3, 0.7) * self.w, self.rng.uniform(0.3, 0.7) * self.h
        for _ in range(40):
            a = self.rng.uniform(0, TAU)
            sp = self.rng.uniform(80, 300) * self.unit
            self.bits.add(x, y, math.cos(a) * sp, math.sin(a) * sp, self.rng.uniform(0.5, 1.0), 5 * self.unit, 1.0,
                          (255, self.rng.randrange(120, 230), 40), (0, 0, 0), drag=2.0)
        if len(self.stones) < STONES + 3:
            self._raise()
        self.count("mashes")

    # ------------------------------------------------------------------ simulation
    def update(self, dt, people, now):
        self.now = now
        u = self.unit
        feet = walkers(self, people)
        if not self.started:
            # now is app uptime. Start the opening stones' lifetimes on scene entry.
            for s in self.stones:
                s.born += now
                s.sink_at += now
            self.started = True
        for s in self.stones:
            on = {p.pid for p in feet if math.hypot(p.x - s.x, p.y - s.y) < s.r * 1.05}
            if on and s.sinking is not None:
                s.sinking = None
                s.sink_at = now + 5.0
            if s.off:
                s.off = {pid: t for pid, t in s.off.items() if now - t <= 1.0}
            fresh = [pid for pid in on - s.on if now - s.off.get(pid, -1e9) > 1.0]
            if s.sinking is None and fresh:
                self._hop(s)
            for pid in s.on - on:
                s.off[pid] = now
            s.on = on
            if s.sinking is None and now >= s.sink_at:
                if s.on:
                    s.sink_at = now + 5.0          # never sink under someone
                else:
                    s.sinking = now
        for p in feet:
            if any(s.sinking is None and math.hypot(p.x - s.x, p.y - s.y) < s.r * 1.05 for s in self.stones):
                continue
            last = self.trail.get(p.pid)
            if last is None or math.hypot(p.x - last[0], p.y - last[1]) > 22 * u or now - last[2] > 2.5:
                self._cool(p.x, p.y, max(34 * u, p.r * 0.9))
                self.trail[p.pid] = (p.x, p.y, now)
        here = {p.pid for p in feet}
        self.trail = {k: v for k, v in self.trail.items() if k in here}
        gone = [s for s in self.stones if s.sinking is not None and now - s.sinking > SINK]
        for s in gone:
            self.stones.remove(s)
        while len(self.stones) < STONES and self._raise():
            pass
        life = CRUST_S[0] + CRUST_S[1]
        self.crusts = [c for c in self.crusts if now - c[3] < life]
        if self.rng.random() < dt * 1.5:            # lava bubbles: blup
            x, y = self.rng.uniform(0.05, 0.95) * self.w, self.rng.uniform(0.05, 0.95) * self.h
            if self._stone_at(x, y) is None:
                self.blobs.append([x, y, self.rng.uniform(8, 18) * u, now])
        self.blobs = [b for b in self.blobs if now - b[3] < 1.2]
        self.bits.update(dt)

    # ------------------------------------------------------------------ drawing
    def draw(self, surf):
        t = self.now
        m = self.margin
        ox = m + math.sin(t * 0.13) * m * 0.8
        oy = m + math.cos(t * 0.11) * m * 0.8
        surf.blit(self.lava, (-ox, -oy))            # the lava drifts, slowly
        for x, y, r, born in self.blobs:
            f = (t - born) / 1.2
            if f < 0.8:
                pygame.draw.circle(surf, (255, 220, 110), (x, y), r * (0.4 + f))
            else:
                pygame.draw.circle(surf, (255, 200, 90), (x, y), r * 1.4 * (1 + (f - 0.8) * 3), max(1, lw(self, 1.5)))
        life = CRUST_S[0] + CRUST_S[1]
        for x, y, r, born in self.crusts:
            age = t - born
            k = 1.0 if age < CRUST_S[0] else max(0.0, 1 - (age - CRUST_S[0]) / CRUST_S[1])
            if k <= 0 or age >= life:
                continue
            img = self._crust_sprite(2 * r * (0.75 + 0.25 * k), k)
            surf.blit(img, img.get_rect(center=(int(x), int(y))))
        for s in self.stones:
            grow = min(1.0, (t - s.born) / RISE)
            if s.sinking is not None:
                grow = max(0.0, 1 - (t - s.sinking) / SINK)
            if grow <= 0.02:
                continue
            base = self.stone_lit if (t - s.lit < 1.5 or s.on) else self.stone_img
            img = base if grow >= 1 else pygame.transform.smoothscale(base, (max(2, int(base.get_width() * grow)),) * 2)
            surf.blit(img, img.get_rect(center=(int(s.x), int(s.y))))
            if s.on:      # someone's safe on it: a little star
                pygame.draw.polygon(surf, (255, 240, 160), star(s.x, s.y - s.r * 0.15, s.r * 0.28))
        self.bits.draw(surf)

    # ------------------------------------------------------------------ interface
    def gauges(self):
        return {"stones": len(self.stones), "crusts": len(self.crusts)}

    def state(self):
        return {"stones": [[round(s.x), round(s.y), sorted(s.on)] for s in self.stones]}
