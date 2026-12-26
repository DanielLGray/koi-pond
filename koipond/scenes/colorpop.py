"""Color pop: big bubbles in four colours. The edge of the floor glows in one of them: pop those!

No reading needed. The glowing frame round the floor shows the colour to find, and those bubbles
sparkle. Popping one rings a chime and lights a star; five stars and every bubble bursts into
confetti, then a new colour starts. Other colours still pop (nothing is ever wrong), just without
the star.
"""
from __future__ import annotations

import math

import pygame

from .common import TAU, Particles, Scene, lw, mix
from .toys import Sounds, star, walkers

COLORS = [(250, 70, 70), (255, 214, 40), (70, 150, 255), (70, 220, 100)]   # red, yellow, blue, green
NAMES = ["red", "yellow", "blue", "green"]
RADII = (42, 52)          # at 960x540
STARS = 5
QUIET_S = 45.0            # nobody finds the colour for this long: try another


class Ball:
    __slots__ = ("x", "y", "vx", "vy", "color", "size", "r", "phase", "born")

    def __init__(self, x, y, vx, vy, color, size, r, phase, born):
        self.x, self.y, self.vx, self.vy = x, y, vx, vy
        self.color, self.size, self.r, self.phase, self.born = color, size, r, phase, born


def ball_sprite(r, color, rim):
    size = int(2 * r + 8)
    c = size / 2
    s = pygame.Surface((size, size), pygame.SRCALPHA)
    pygame.draw.circle(s, mix(color, (0, 0, 0), 0.25) + (255,), (c, c), r)
    pygame.draw.circle(s, color + (255,), (c - r * 0.06, c - r * 0.06), r * 0.86)
    if rim:
        pygame.draw.circle(s, mix(color, (255, 255, 255), 0.6) + (255,), (c, c), r, max(2, int(r / 12)))
    pygame.draw.ellipse(s, (255, 255, 255, 220), (c - r * 0.6, c - r * 0.62, r * 0.62, r * 0.4))
    pygame.draw.circle(s, (255, 255, 255, 150), (c + r * 0.45, c + r * 0.42), max(2, r * 0.09))
    return s


class ColorPop(Scene):
    name = "colorpop"
    title = "Color pop"
    TARGET = 12

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        u = self.unit
        self.radii = [r * u for r in RADII]
        self.sprites = [[ball_sprite(r, c, self.outline) for r in self.radii] for c in COLORS]
        self.want = self.rng.randrange(len(COLORS))
        self.stars = 0
        self.last_find = None
        self.party_until = -1.0
        self.balls = []
        self.rings = []           # [x, y, r, color, age]
        self.bits = Particles()
        self.sounds = Sounds()
        self.counters = {"found": 0, "popped": 0, "rounds": 0}
        for _ in range(self.TARGET):
            self._spawn()

    # ------------------------------------------------------------------ bubbles
    def _spawn(self, color=None, x=None, y=None):
        if self.party_until > 0:
            return
        rng = self.rng
        wanted = sum(1 for b in self.balls if b.color == self.want)
        if color is None:
            # (more of the colour asked for, for a child who keeps popping others: play.py)
            color = self.want if wanted < max(2, min(6, round(3 * self.ease))) else rng.randrange(len(COLORS))
        size = rng.randrange(len(self.radii))
        r = self.radii[size]
        if x is None:
            for _ in range(20):       # somewhere free, away from the edge
                x, y = rng.uniform(0.12, 0.88) * self.w, rng.uniform(0.15, 0.85) * self.h
                if all(math.hypot(b.x - x, b.y - y) > b.r + r + 10 * self.unit for b in self.balls):
                    break
        a = rng.uniform(0, TAU)
        sp = rng.uniform(10, 18) * self.unit
        b = Ball(x, y, math.cos(a) * sp, math.sin(a) * sp, color, size, r, rng.uniform(0, TAU), self.now)
        self.balls.append(b)
        return b

    def _pop(self, b):
        if b not in self.balls or self.now - b.born < 0.5:
            return
        self.balls.remove(b)
        col = COLORS[b.color]
        self.rings.append([b.x, b.y, b.r, col, 0.0])
        found = b.color == self.want and self.party_until < self.now
        for _ in range(14 if found else 7):
            a = self.rng.uniform(0, TAU)
            sp = self.rng.uniform(100, 260) * self.unit
            self.bits.add(b.x, b.y, math.cos(a) * sp, math.sin(a) * sp, self.rng.uniform(0.35, 0.6),
                          (5 if found else 3) * self.unit, 1.0, col, (0, 0, 0), drag=2.5)
        self.count("popped")
        if found:
            self.stars += 1
            self.last_find = self.now
            self.count("found")
            self.sounds.play("chime", 1.0, gap=0.08)
            if self.stars >= STARS:
                self._party()
        else:
            self.sounds.play("pop", 0.7, gap=0.05)

    def _party(self):
        """Five stars: everything bursts into confetti, then a new colour."""
        self.party_until = self.now + 2.5
        self.sounds.play("cheer", 1.0, gap=1.0)
        self.count("rounds")
        rng = self.rng
        for _ in range(90):
            x, y = rng.uniform(0.1, 0.9) * self.w, rng.uniform(0.1, 0.9) * self.h
            a = rng.uniform(0, TAU)
            sp = rng.uniform(40, 220) * self.unit
            self.bits.add(x, y, math.cos(a) * sp, math.sin(a) * sp, rng.uniform(0.8, 1.6), 5 * self.unit, 2.0,
                          COLORS[rng.randrange(len(COLORS))], (0, 0, 0), drag=1.5)
        for b in self.balls:
            self.rings.append([b.x, b.y, b.r, COLORS[b.color], 0.0])
        self.balls = []

    def _new_round(self):
        self.want = (self.want + self.rng.randrange(1, len(COLORS))) % len(COLORS)
        self.stars = 0
        self.last_find = self.now
        self.party_until = -1.0
        for _ in range(self.TARGET):
            self._spawn()

    # ------------------------------------------------------------------ input
    def poke(self, x, y):
        for b in self.balls:
            if math.hypot(b.x - x, b.y - y) < b.r + 10 * self.unit:
                self._pop(b)
                return

    def splash(self, x, y, strength=0.6):
        for b in self.balls:
            if math.hypot(b.x - x, b.y - y) < b.r + 40 * self.unit:
                self._pop(b)
                return
        if len(self.balls) < self.TARGET + 6:
            self._spawn(x=x, y=y)

    def mash(self):
        for _ in range(3):
            if len(self.balls) < self.TARGET + 6:
                self._spawn(color=self.want)
        self.count("mashes")

    # ------------------------------------------------------------------ simulation
    def update(self, dt, people, now):
        self.now = now
        u = self.unit
        if self.last_find is None:
            self.last_find = now
            for b in self.balls:
                b.born = now
        if self.party_until > 0 and now >= self.party_until:
            self._new_round()
        if self.party_until < 0 and now - self.last_find > QUIET_S:
            self.want = (self.want + 1) % len(COLORS)       # gently try another colour
            self.last_find = now
            # A full board won't spawn replacements until someone pops a ball.
            need = 3 - sum(b.color == self.want for b in self.balls)
            others = [b for b in self.balls if b.color != self.want]
            for b in others[:max(0, need)]:
                b.color = self.want
        for p in walkers(self, people):
            for b in list(self.balls):
                if math.hypot(b.x - p.x, b.y - p.y) < b.r + p.r * 0.6:
                    self._pop(b)
        m = 0.1 * min(self.w, self.h)
        for b in self.balls:
            b.phase += dt
            a = math.sin(b.phase * 0.4 + b.color) * 2.2
            k = min(1.0, dt * 0.4)
            b.vx += (math.cos(a) * 14 * u - b.vx) * k
            b.vy += (math.sin(a) * 14 * u - b.vy) * k
            if b.x < m + b.r:
                b.vx += 40 * u * dt
            elif b.x > self.w - m - b.r:
                b.vx -= 40 * u * dt
            if b.y < m + b.r:
                b.vy += 40 * u * dt
            elif b.y > self.h - m - b.r:
                b.vy -= 40 * u * dt
        bs = self.balls
        for i in range(len(bs)):
            a = bs[i]
            for j in range(i + 1, len(bs)):
                c = bs[j]
                dx, dy = c.x - a.x, c.y - a.y
                lim = a.r + c.r + 6 * u
                if abs(dx) < lim and abs(dy) < lim:
                    d = math.hypot(dx, dy) or 1.0
                    if d < lim:
                        f = (lim - d) * 0.5
                        a.x -= dx / d * f
                        a.y -= dy / d * f
                        c.x += dx / d * f
                        c.y += dy / d * f
        for b in bs:
            b.x += b.vx * dt
            b.y += b.vy * dt
        if self.party_until < 0 and len(self.balls) < self.TARGET and self.rng.random() < dt * 1.5:
            self._spawn()
        for r in self.rings:
            r[4] += dt
        self.rings = [r for r in self.rings if r[4] < 0.35]
        self.bits.update(dt)

    # ------------------------------------------------------------------ drawing
    def draw(self, surf):
        surf.fill((0, 0, 0) if self.minimal else (12, 12, 22))
        u, t = self.unit, self.now
        col = COLORS[self.want]
        if self.party_until < 0:
            # The colour to find: a glowing frame round the whole floor, breathing slowly
            k = 0.85 + 0.15 * math.sin(t * 3.0)    # (never dim: it's the one cue to what to find)
            inset = int(48 * u)   # (inside the carpet preset's soft edge)
            pygame.draw.rect(surf, mix((0, 0, 0), col, k), (inset, inset, self.w - 2 * inset, self.h - 2 * inset),
                             lw(self, 7), border_radius=int(30 * u))
            # Stars along the top and bottom edges (seen from either side of the floor)
            for row_y in (inset + 34 * u, self.h - inset - 34 * u):
                for i in range(STARS):
                    x = self.w / 2 + (i - (STARS - 1) / 2) * 62 * u
                    pts = star(x, row_y, 22 * u)
                    if i < self.stars:
                        pygame.draw.polygon(surf, (255, 220, 70), pts)
                    else:
                        pygame.draw.polygon(surf, mix((0, 0, 0), (150, 150, 160), 0.6), pts, max(1, lw(self, 1.5)))
        for b in self.balls:
            grow = min(1.0, (t - b.born) / 0.5)          # new ones swell into view
            wob = 1.0 + 0.04 * math.sin(b.phase * 2.1)
            spr = self.sprites[b.color][b.size]
            if grow < 1.0:
                spr = pygame.transform.smoothscale(spr, (max(2, int(spr.get_width() * grow)),) * 2)
            surf.blit(spr, (b.x - spr.get_width() / 2, b.y - spr.get_height() / 2 * wob))
            if b.color == self.want and self.party_until < 0:   # the ones to find sparkle
                for k in range(6):
                    a = t * 1.6 + k * TAU / 6
                    rr = b.r * 1.25
                    pygame.draw.circle(surf, mix(col, (255, 255, 255), 0.5),
                                       (b.x + math.cos(a) * rr, b.y + math.sin(a) * rr), max(2, int(4 * u)))
        for x, y, r, c, age in self.rings:
            f = age / 0.35
            pygame.draw.circle(surf, mix((0, 0, 0), c, 1 - f), (x, y), r * (1 + 0.8 * f), max(1, lw(self, 4 * (1 - f))))
        self.bits.draw(surf)

    # ------------------------------------------------------------------ interface
    def self_motion_near(self, x, y):
        return any((b.x - x) ** 2 + (b.y - y) ** 2 < (b.r + 25) ** 2 for b in self.balls)

    def gauges(self):
        return {"balls": len(self.balls), "stars": self.stars}

    def state(self):
        return {"want": NAMES[self.want], "stars": self.stars,
                "balls": [[round(b.x), round(b.y), NAMES[b.color]] for b in self.balls]}
