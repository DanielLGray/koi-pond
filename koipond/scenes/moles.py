"""Stomp the moles: moles pop up out of holes in the grass. Stomp one and it squeaks, sees stars,
and ducks back down.

Made for small children: moles stay up a good while, they come up near whoever is playing, and one
that goes back down unstomped just pops up somewhere else - there's no score to lose. Each mole
turns to look at the nearest person.
"""
from __future__ import annotations

import math

import numpy as np
import pygame

from .common import TAU, Particles, Scene, lw, mix, noise, to_surface
from .toys import Sounds, star, walkers

HOLE_R = 50.0        # at 960x540
UP_S = (3.5, 5.0)    # how long a mole stays up (grown-ups: much less)
UP_S_ADULT = (1.4, 2.4)
RISE = 0.25


class Mole:
    __slots__ = ("x", "y", "state", "t", "until", "face")

    def __init__(self, x, y):
        self.x, self.y = x, y
        self.state = "down"     # down / rising / up / bonked / sinking
        self.t = -1e9           # when it entered this state
        self.until = 0.0
        self.face = 0.0         # which way it looks (radians)


def mole_sprite(r, look):
    """A mole's head seen from above, facing up the screen. look: "open", "blink" or "dizzy"."""
    size = int(r * 2.6)
    c = size / 2
    s = pygame.Surface((size, size), pygame.SRCALPHA)
    fur, dark = (130, 88, 55), (80, 52, 32)
    for px in (-0.55, 0.55):          # paws on the rim of the hole
        pygame.draw.ellipse(s, (240, 160, 170), (c + px * r - r * 0.28, c - r * 0.95, r * 0.56, r * 0.36))
    pygame.draw.circle(s, dark, (c, c), r)
    pygame.draw.circle(s, fur, (c, c + r * 0.04), r * 0.92)
    pygame.draw.ellipse(s, (205, 165, 125), (c - r * 0.42, c - r * 0.82, r * 0.84, r * 0.7))   # snout
    pygame.draw.circle(s, (240, 110, 140), (c, c - r * 0.72), r * 0.18)                         # nose
    pygame.draw.circle(s, (255, 190, 205), (c - r * 0.05, c - r * 0.77), r * 0.06)
    for sx in (-1, 1):                # whiskers
        for k in (-1, 0, 1):
            pygame.draw.line(s, (60, 40, 25), (c + sx * r * 0.25, c - r * 0.55 + k * r * 0.08),
                             (c + sx * r * 0.85, c - r * 0.62 + k * r * 0.18), max(1, int(r / 30)))
    for ex in (-0.32, 0.32):          # eyes
        x, y = c + ex * r, c - r * 0.25
        if look == "open":
            pygame.draw.circle(s, (20, 14, 10), (x, y), r * 0.13)
            pygame.draw.circle(s, (255, 255, 255), (x - r * 0.04, y - r * 0.04), r * 0.045)
        elif look == "blink":
            pygame.draw.line(s, (20, 14, 10), (x - r * 0.12, y), (x + r * 0.12, y), max(2, int(r / 14)))
        else:                         # dizzy: little crosses
            k = r * 0.1
            pygame.draw.line(s, (20, 14, 10), (x - k, y - k), (x + k, y + k), max(2, int(r / 16)))
            pygame.draw.line(s, (20, 14, 10), (x - k, y + k), (x + k, y - k), max(2, int(r / 16)))
    return s


class Moles(Scene):
    name = "moles"
    title = "Stomp the moles"

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        u = self.unit
        self.R = HOLE_R * u
        self.moles = []
        rows = (2, 3, 2)          # a loose honeycomb of seven holes
        for ri, n in enumerate(rows):
            for k in range(n):
                x = self.w * (k + 1) / (n + 1) + self.rng.uniform(-30, 30) * u
                y = self.h * (ri + 1) / (len(rows) + 1) + self.rng.uniform(-20, 20) * u
                self.moles.append(Mole(x, y))
        self.bg = self._field()
        self.looks = {k: mole_sprite(self.R * 0.9, k) for k in ("open", "blink", "dizzy")}
        self.next_up = 1.0
        self.bits = Particles()
        self.sounds = Sounds()
        self.counters = {"bonks": 0, "ups": 0, "escaped": 0}

    def _field(self):
        rng = np.random.default_rng(self.rng.randrange(1 << 30))
        h, w = self.h, self.w
        g = noise(w, h, 9, rng)
        img = np.stack([25 + 25 * g, 70 + 50 * g, 22 + 18 * g], axis=-1).astype(np.float32)
        img *= 0.22 if self.minimal else 0.85
        surf = to_surface(img)
        rim = (150, 110, 70) if self.minimal or self.outline else (110, 78, 48)
        for m in self.moles:
            pygame.draw.circle(surf, rim, (m.x, m.y), self.R * 1.12)              # a ring of dug-up earth
            for _ in range(8):
                a = rng.uniform(0, TAU)
                d = self.R * rng.uniform(1.1, 1.35)
                pygame.draw.circle(surf, mix(rim, (60, 40, 25), 0.3), (m.x + math.cos(a) * d, m.y + math.sin(a) * d),
                                   self.R * rng.uniform(0.08, 0.16))
            pygame.draw.circle(surf, (14, 9, 6), (m.x, m.y), self.R * 0.95)       # the hole
        return surf

    # ------------------------------------------------------------------ moles
    def _up_time(self):
        if self.audience == "adult":
            return self.rng.uniform(*UP_S_ADULT)
        return self.rng.uniform(*UP_S) * self.ease      # (longer for a child who keeps missing)

    def _rise(self, m):
        m.state, m.t = "rising", self.now
        m.until = self.now + RISE + self._up_time()
        self.count("ups")
        self.sounds.play("peek", 0.6, gap=0.1)

    def _bonk(self, m):
        if m.state not in ("rising", "up"):
            return False
        m.state, m.t = "bonked", self.now
        self.count("bonks")
        self.sounds.play("squeak", 1.0, gap=0.08)
        for k in range(12):
            a = k * TAU / 12
            sp = self.rng.uniform(120, 220) * self.unit
            self.bits.add(m.x, m.y, math.cos(a) * sp, math.sin(a) * sp, 0.5, 5 * self.unit, 1.0,
                          (255, 230, 90), (0, 0, 0), drag=3.0)
        return True

    def _nearest(self, x, y, states):
        best = [m for m in self.moles if m.state in states]
        return min(best, key=lambda m: (m.x - x) ** 2 + (m.y - y) ** 2, default=None)

    # ------------------------------------------------------------------ input
    def poke(self, x, y):
        m = self._nearest(x, y, ("rising", "up"))
        if m and math.hypot(m.x - x, m.y - y) < self.R * 1.2:
            self._bonk(m)
            return
        m = self._nearest(x, y, ("down",))
        if m:
            self._rise(m)

    def splash(self, x, y, strength=0.6):
        self.poke(x, y)

    def mash(self):
        """Mole party: everyone up at once."""
        for m in self.moles:
            if m.state == "down":
                self._rise(m)
        self.count("parties")

    # ------------------------------------------------------------------ simulation
    def update(self, dt, people, now):
        self.now = now
        feet = walkers(self, people)
        for m in self.moles:
            if feet:
                p = min(feet, key=lambda q: (q.x - m.x) ** 2 + (q.y - m.y) ** 2)
                want = math.atan2(p.y - m.y, p.x - m.x)
                d = (want - m.face + math.pi) % TAU - math.pi
                m.face += d * min(1.0, dt * 4)
            if m.state in ("rising", "up"):
                if any(math.hypot(p.x - m.x, p.y - m.y) < self.R * 0.95 + p.r * 0.3 for p in feet):
                    self._bonk(m)
                    continue
            if m.state == "rising" and now - m.t >= RISE:
                m.state, m.t = "up", now
            elif m.state == "up" and now >= m.until:
                m.state, m.t = "sinking", now
                self.count("escaped")
            elif m.state == "bonked" and now - m.t >= 0.9:
                m.state, m.t = "sinking", now
            elif m.state == "sinking" and now - m.t >= RISE:
                m.state, m.t = "down", now
        up = sum(1 for m in self.moles if m.state != "down")
        most = 3 if self.audience == "adult" else 2
        self.next_up -= dt
        if self.next_up <= 0 and up < most:
            # (not right under someone: they should get to stomp, not just stand there)
            down = [m for m in self.moles if m.state == "down" and now - m.t > 1.0
                    and not any(math.hypot(p.x - m.x, p.y - m.y) < max(self.R * 1.2, self.R * 0.95 + p.r * 0.3)
                                for p in feet)]
            if down:
                # Near whoever's playing, so small legs can reach
                def weight(m):
                    if not feet:
                        return 1.0
                    d = min(math.hypot(p.x - m.x, p.y - m.y) for p in feet)
                    return 1.0 + 4.0 * max(0.0, 1.0 - d / (400 * self.unit))
                self._rise(self.rng.choices(down, weights=[weight(m) for m in down])[0])
            self.next_up = self.rng.uniform(1.0, 2.2)
        self.bits.update(dt)

    # ------------------------------------------------------------------ drawing
    def _turned(self, look, deg, k):
        """The sprite turned and scaled. A mole that's up (most of the time) is turned to the
        nearest 4 degrees and kept: turning and scaling half a dozen sprites every frame was the
        scene's biggest cost, and the result wasn't in the screen's pixel format either."""
        if k < 1.0:
            return pygame.transform.rotozoom(self.looks[look], deg, k)
        cache = self.__dict__.setdefault("_turn_cache", {})
        key = (look, int(round(deg / 4.0)) % 90)
        img = cache.get(key)
        if img is None:
            if len(cache) > 270:
                cache.clear()
            img = pygame.transform.rotozoom(self.looks[look], key[1] * 4.0, 1.0)
            try:
                img = img.convert_alpha()
            except pygame.error:     # (no display: tests)
                pass
            cache[key] = img
        return img

    def draw(self, surf):
        surf.blit(self.bg, (0, 0))
        t = self.now
        for m in self.moles:
            if m.state == "down":
                continue
            age = t - m.t
            k = {"rising": min(1.0, age / RISE), "sinking": max(0.0, 1 - age / RISE)}.get(m.state, 1.0)
            if k <= 0.02:
                continue
            if m.state == "bonked":
                look = "dizzy"
            else:
                look = "blink" if (t * 0.7 + m.x) % 3.0 < 0.15 else "open"
            # (the sprite faces up the screen: turn it toward the nearest person)
            img = self._turned(look, -math.degrees(m.face) - 90, k)
            wob = math.sin(t * 9 + m.x) * 2 * self.unit if m.state == "up" else 0
            surf.blit(img, img.get_rect(center=(int(m.x + wob), int(m.y))))
            if m.state == "bonked":          # stars round its head
                for i in range(3):
                    a = t * 5 + i * TAU / 3
                    rr = self.R * 0.7
                    pygame.draw.polygon(surf, (255, 235, 90),
                                        star(m.x + math.cos(a) * rr, m.y + math.sin(a) * rr * 0.6, 11 * self.unit))
        if self.outline:
            for m in self.moles:            # (on a dark floor, keep the holes easy to see)
                pygame.draw.circle(surf, (190, 150, 100), (m.x, m.y), self.R * 1.12, lw(self, 1))
        self.bits.draw(surf)

    # ------------------------------------------------------------------ interface
    def self_motion_near(self, x, y):
        return any(m.state != "down" and (m.x - x) ** 2 + (m.y - y) ** 2 < (self.R * 1.3) ** 2 for m in self.moles)

    def gauges(self):
        return {"up": sum(1 for m in self.moles if m.state != "down")}

    def state(self):
        return {"moles": [[round(m.x), round(m.y), m.state] for m in self.moles]}
