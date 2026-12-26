"""Bubbles: iridescent soap bubbles drift across the floor. Step on them to pop them.

Big bubbles burst into smaller ones, moving people blow nearby bubbles away, and now
and then a bubble machine at the edge sends in a stream of new ones.
"""
from __future__ import annotations

import colorsys
import math

import numpy as np
import pygame

from .common import TAU, Particles, Scene, edge_fade, mix, noise, to_surface

RADII = (12, 17, 24, 33, 45, 60)   # at 960x540; the biggest two split when popped
HUES = 6                           # colour variants per size, cycled for a shimmer


def bubble_sprite(r, hue0, boost=1.0):
    """boost > 1 (dark floors): thicker, brighter rim and a little more body, so it reads on wood."""
    pad = 3
    size = int(2 * r + 2 * pad)
    c = size / 2
    s = pygame.Surface((size, size), pygame.SRCALPHA)
    pygame.draw.circle(s, (140, 180, 255, int(min(90, 22 * boost))), (c, c), r)               # film
    pygame.draw.circle(s, (210, 230, 255, int(min(120, 28 * boost))), (c, c), r * 0.78, max(1, int(r / 10)))
    n = 40
    width = max(2, int(r / 11 * boost))
    for k in range(n):
        a0, a1 = k / n * TAU, (k + 1.15) / n * TAU
        hue = (hue0 + k / n + 0.18 * math.sin(3 * a0)) % 1.0
        rr, gg, bb = colorsys.hsv_to_rgb(hue, 0.55, 1.0)
        alpha = int(110 + 110 * (0.5 + 0.5 * math.cos(a0 - 3.9)))      # brighter toward the light
        if boost > 1:
            alpha = min(255, int(alpha * 1.25 + 40))
            rr, gg, bb = (rr * 0.6 + 0.4, gg * 0.6 + 0.4, bb * 0.6 + 0.4)  # paler = brighter on wood
        pygame.draw.line(s, (int(rr * 255), int(gg * 255), int(bb * 255), alpha),
                         (c + math.cos(a0) * r, c + math.sin(a0) * r),
                         (c + math.cos(a1) * r, c + math.sin(a1) * r), width)
    arc = [(c + math.cos(a) * r * 0.72, c - math.sin(a) * r * 0.72) for a in np.linspace(1.95, 2.85, 12)]
    pygame.draw.lines(s, (255, 255, 255, 200), False, arc, max(2, int(r / 9)))      # window reflection
    pygame.draw.circle(s, (255, 255, 255, 230), (c - r * 0.45, c - r * 0.42), max(1.5, r * 0.09))
    pygame.draw.circle(s, (255, 255, 255, 90), (c + r * 0.5, c + r * 0.5), max(1.0, r * 0.06))
    return s


class Bubble:
    __slots__ = ("x", "y", "vx", "vy", "size", "r", "hue", "phase", "age", "life")

    def __init__(self, x, y, vx, vy, size, r, hue, phase, life):
        self.x, self.y, self.vx, self.vy = x, y, vx, vy
        self.size, self.r, self.hue, self.phase = size, r, hue, phase
        self.age = 0.0
        self.life = life  # real bubbles don't last forever


class Pop:
    __slots__ = ("x", "y", "r", "age", "base")

    def __init__(self, x, y, r, base):
        self.x, self.y, self.r, self.base, self.age = x, y, r, base, 0.0


class Bubbles(Scene):
    name = "bubbles"
    title = "Bubbles"
    LIFE_POP = 0.28

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        bc = cfg["bubbles"]
        self.target = int(bc["count"])
        self.show_score = bool(bc["show_score"])
        k = self.unit * float(bc["size"])
        self.radii = [r * k for r in RADII]
        boost = float(cfg["display"]["line_scale"]) if cfg["display"]["outline"] else 1.0
        self.sprites = [[bubble_sprite(r, h / HUES, boost) for h in range(HUES)] for r in self.radii]
        self.minimal = cfg["display"]["backdrop"] == "minimal"
        self.bg, self.bg_color = self._background()
        self.bubbles = []
        self.pops = []
        self.drops = Particles()
        self.popped = 0
        self.stream = None
        self.blowing = None   # [bubble, seconds held] while the right button is down
        self.next_stream = self.rng.uniform(6, 14)
        self.counters = {"popped": 0, "expired": 0, "spawned": 0, "streams": 0, "splits": 0}
        for _ in range(self.target):
            self._spawn(self.rng.uniform(0.05, 0.95) * self.w, self.rng.uniform(0.05, 0.95) * self.h)

    def _background(self):
        rng = np.random.default_rng(self.rng.randrange(1 << 30))
        h, w = self.h, self.w
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        d = np.sqrt(((xx - w * 0.5) / (w * 0.5)) ** 2 + ((yy - h * 0.5) / (h * 0.5)) ** 2)
        t = np.clip(d / 1.3, 0, 1)[..., None]
        img = np.array([16, 18, 44], np.float32) * (1 - t) + np.array([3, 3, 12], np.float32) * t
        img *= (0.8 + 0.4 * noise(w, h, 7, rng))[..., None]
        stars = rng.random((h, w)) > 0.9993  # a few faint specks of light
        img[stars] += 40
        if self.cfg["display"]["backdrop"] == "minimal":
            img *= 0.15  # on a dark floor the backdrop only greys the wood: let the floor show
        bg = to_surface(edge_fade(img))
        return bg, (10, 11, 28)

    # ------------------------------------------------------------------ bubbles
    def _spawn(self, x, y, size=None, vx=None, vy=None):
        rng = self.rng
        if size is None:
            size = rng.choices(range(len(RADII)), weights=(3, 4, 4, 3, 2, 1))[0]
        if vx is None:
            a = rng.uniform(0, TAU)
            sp = rng.uniform(8, 22) * self.unit
            vx, vy = math.cos(a) * sp, math.sin(a) * sp
        b = Bubble(x, y, vx, vy, size, self.radii[size], rng.randrange(HUES), rng.uniform(0, TAU),
                   rng.uniform(25, 60))
        self.bubbles.append(b)
        self.count("spawned")
        return b

    def _spawn_from_edge(self):
        rng = self.rng
        side = rng.choice("lrtb")
        m = 70 * self.unit
        if side in "lr":
            x = -m if side == "l" else self.w + m
            y = rng.uniform(0.15, 0.85) * self.h
        else:
            x = rng.uniform(0.15, 0.85) * self.w
            y = -m if side == "t" else self.h + m
        tx, ty = rng.uniform(0.3, 0.7) * self.w, rng.uniform(0.3, 0.7) * self.h
        d = math.hypot(tx - x, ty - y) or 1.0
        sp = rng.uniform(20, 40) * self.unit
        self._spawn(x, y, vx=(tx - x) / d * sp, vy=(ty - y) / d * sp)

    def pop(self, b, by=None, natural=False):
        if b not in self.bubbles:
            return
        self.bubbles.remove(b)
        if natural:
            self.count("expired")
        else:
            self.popped += 1
            self.count("popped")
        bg = self._bg_at(b.x, b.y)
        self.pops.append(Pop(b.x, b.y, b.r, bg))
        rng = self.rng
        for _ in range(8 + int(b.r / 6)):
            a = rng.uniform(0, TAU)
            sp = rng.uniform(90, 200) * self.unit
            self.drops.add(b.x + math.cos(a) * b.r, b.y + math.sin(a) * b.r, math.cos(a) * sp, math.sin(a) * sp,
                           rng.uniform(0.25, 0.45), rng.uniform(1.5, 2.8) * self.unit, 0.4,
                           (220, 235, 255), bg, drag=3.0)
        if b.size >= 4 and not natural and len(self.bubbles) < self.target * 2.5:  # big ones burst into small
            self.count("splits")
            for k in range(3):
                a = rng.uniform(0, TAU) if by is None else math.atan2(b.y - by.y, b.x - by.x) + (k - 1) * 0.9
                sp = rng.uniform(60, 90) * self.unit
                nb = self._spawn(b.x + math.cos(a) * b.r * 0.5, b.y + math.sin(a) * b.r * 0.5,
                                 size=b.size - 3, vx=math.cos(a) * sp, vy=math.sin(a) * sp)
                nb.age = -0.4  # can't be popped for a moment, so they visibly fly out

    def poke(self, x, y):
        for b in list(self.bubbles):
            if math.hypot(b.x - x, b.y - y) < b.r + 10 * self.unit:
                self.pop(b)
                return
        if len(self.bubbles) < self.target * 2.5:   # clicking all afternoon can't fill the floor
            self._spawn(x, y, size=self.rng.randrange(2, 5))

    # Mouse and keyboard
    def press(self, x, y, button):
        if button == 3:     # hold the right button to blow a bubble that grows until you let go
            if self.blowing is None:
                b = self._spawn(x, y, size=0, vx=0.0, vy=0.0)
                b.age = -5.0
                self.blowing = [b, 0.0]
        else:
            self.poke(x, y)

    def release(self, x, y, button, vx, vy):
        if button == 3 and self.blowing:
            b = self.blowing[0]
            cap = 160 * self.unit
            b.vx, b.vy = max(-cap, min(cap, vx * 0.35)), max(-cap, min(cap, vy * 0.35))
            b.age = -0.6
            b.life = max(b.life, 40.0)
            self.blowing = None
            self.count("blown")

    def scroll(self, x, y, dy):
        """A gust: wheel away blows the bubbles away from the pointer, toward you pulls them in."""
        u = self.unit
        reach = 330 * u
        for b in self.bubbles:
            ox, oy = b.x - x, b.y - y
            d = math.hypot(ox, oy) or 1.0
            if d < reach and (self.blowing is None or b is not self.blowing[0]):
                push = dy * 70 * u * (1.0 - d / reach)
                b.vx += ox / d * push
                b.vy += oy / d * push
        self.count("gusts")

    def splash(self, x, y, strength=0.6):
        for b in self.bubbles:
            if b.age > 0 and math.hypot(b.x - x, b.y - y) < b.r + 50 * self.unit:
                self.pop(b)
                return
        if len(self.bubbles) < self.target * 2.5:
            self._spawn(x, y, size=self.rng.randrange(1, 3))

    def hear(self, kind, value):
        """Singing blows bubbles in from the edge, more when it's louder."""
        if kind != "voice":
            return super().hear(kind, value)
        if len(self.bubbles) < self.target * 2 and self.rng.random() < 0.3 + 0.6 * value[1]:
            self._spawn_from_edge()
            self.count("sung")

    def mash(self):
        """A bubble fountain."""
        rng = self.rng
        x, y = rng.uniform(0.3, 0.7) * self.w, rng.uniform(0.3, 0.7) * self.h
        for k in range(10):
            if len(self.bubbles) >= self.target * 2.5:
                break
            a = k * math.tau / 10 + rng.uniform(-0.2, 0.2)
            sp = rng.uniform(80, 140) * self.unit
            nb = self._spawn(x, y, size=rng.randrange(0, 4), vx=math.cos(a) * sp, vy=math.sin(a) * sp)
            nb.age = -0.5
        self.count("fountains")

    def _bg_at(self, x, y):
        c = self.bg.get_at((int(min(self.w - 1, max(0, x))), int(min(self.h - 1, max(0, y)))))
        return (c[0], c[1], c[2])

    # ------------------------------------------------------------------ simulation
    def update(self, dt, people, now):
        level = getattr(self, "level", 0)
        if level and len(self.bubbles) < 90 and self.rng.random() < level * dt * 12:
            self._spawn_from_edge()
        self.now = now
        rng = self.rng
        t = now
        W, H, u = self.w, self.h, self.unit
        if self.blowing:
            b, held = self.blowing
            if b not in self.bubbles:
                self.blowing = None
            elif self.pointer is None:      # the mouse went to sleep: let it go
                self.release(b.x, b.y, 3, 0.0, 0.0)
            else:
                held += dt
                self.blowing[1] = held
                b.x, b.y = self.pointer
                b.vx = b.vy = 0.0
                b.age = -5.0
                size = min(len(self.radii) - 1, int(held / 0.45))
                if size != b.size:
                    b.size, b.r = size, self.radii[size]

        # Gentle swirling air. It's the curl of a stream function, so it has no sinks for
        # bubbles to pile up in.
        for b in self.bubbles:
            b.age += dt
            x, y = b.x / u, b.y / u
            s1, c1 = math.sin(0.006 * x + 0.21 * t), math.cos(0.006 * x + 0.21 * t)
            s2, c2 = math.sin(0.007 * y + 0.13 * t), math.cos(0.007 * y + 0.13 * t)
            s3, c3 = math.sin(0.004 * x - 0.17 * t + 1.3), math.cos(0.004 * x - 0.17 * t + 1.3)
            s4, c4 = math.sin(0.005 * y + 0.7), math.cos(0.005 * y + 0.7)
            fx = (14.0 * s1 * c2 + 8.0 * c3 * c4) * u
            fy = (-12.0 * c1 * s2 + 6.4 * s3 * s4) * u
            k = min(1.0, dt * 0.35)
            b.vx += (fx - b.vx) * k
            b.vy += (fy - b.vy) * k

        # People: moving ones blow bubbles away; anyone touching a bubble pops it
        for p in people:
            speed = math.hypot(p.vx, p.vy)
            for b in list(self.bubbles):
                dx, dy = b.x - p.x, b.y - p.y
                d = math.hypot(dx, dy) or 1.0
                if d < b.r + p.r * 0.75 and b.age > 0:
                    self.pop(b, p)
                elif speed > 50 * u and d < p.r + 140 * u:
                    push = (1.0 - d / (p.r + 140 * u)) * min(speed, 300 * u) * 1.5 * dt
                    b.vx += (.75*dx/d + .25*p.vx/speed) * push
                    b.vy += (.75*dy/d + .25*p.vy/speed) * push

        # Bubbles nudge each other apart
        bs = self.bubbles
        for i in range(len(bs)):
            a = bs[i]
            for j in range(i + 1, len(bs)):
                b = bs[j]
                dx, dy = b.x - a.x, b.y - a.y
                lim = a.r + b.r
                if abs(dx) < lim and abs(dy) < lim:
                    d = math.hypot(dx, dy) or 1.0
                    if d < lim:
                        f = (lim - d) * 2.0 * dt
                        a.vx -= dx / d * f
                        a.vy -= dy / d * f
                        b.vx += dx / d * f
                        b.vy += dy / d * f

        keep = []
        m = 90 * u
        for b in list(bs):
            b.x += b.vx * dt
            b.y += b.vy * dt
            b.phase += dt * 1.7
            if b.age > b.life:
                self.pop(b, natural=True)
                continue
            # Soft walls once inside the floor (bubbles drift in from outside first)
            inset = b.r + 0.1 * min(W, H)
            if b.age > 4:
                if b.x < inset:
                    b.vx += (inset - b.x) * dt * 2
                elif b.x > W - inset:
                    b.vx -= (b.x - W + inset) * dt * 2
                if b.y < inset:
                    b.vy += (inset - b.y) * dt * 2
                elif b.y > H - inset:
                    b.vy -= (b.y - H + inset) * dt * 2
            if -m * 2 < b.x < W + m * 2 and -m * 2 < b.y < H + m * 2:
                keep.append(b)
        self.bubbles = [b for b in keep if b in self.bubbles]

        # Top up from the edges, and now and then a bubble machine stream
        if len(self.bubbles) < self.target and rng.random() < dt * 1.5:
            self._spawn_from_edge()
        self.next_stream -= dt
        if self.next_stream <= 0 and self.stream is None and len(self.bubbles) < self.target * 1.2:
            side = rng.choice("lrtb")
            x = {"l": -20, "r": W + 20}.get(side, rng.uniform(0.2, 0.8) * W)
            y = {"t": -20, "b": H + 20}.get(side, rng.uniform(0.2, 0.8) * H)
            self.stream = [x, y, math.atan2(H / 2 - y, W / 2 - x), rng.randint(8, 14), 0.0]
            self.next_stream = rng.uniform(12, 24)
            self.count("streams")
        if self.stream:
            s = self.stream
            s[4] -= dt
            if s[4] <= 0:
                a = s[2] + rng.uniform(-0.35, 0.35)
                sp = rng.uniform(70, 120) * u
                nb = self._spawn(s[0], s[1], size=rng.randrange(0, 3), vx=math.cos(a) * sp, vy=math.sin(a) * sp)
                nb.age = -0.5
                nb.life = rng.uniform(8, 16)  # stream bubbles are small and short-lived
                s[3] -= 1
                s[4] = 0.16
                if s[3] <= 0:
                    self.stream = None

        for pop in self.pops:
            pop.age += dt
        self.pops = [p for p in self.pops if p.age < self.LIFE_POP]
        self.drops.update(dt)

    # ------------------------------------------------------------------ drawing
    def draw(self, surf):
        surf.blit(self.bg, (0, 0))
        t = self.now
        for b in self.bubbles:
            hue = (b.hue + int(t * 1.5 + b.phase)) % HUES
            spr = self.sprites[b.size][hue]
            wob = math.sin(b.phase * 2.3) * b.r * 0.03
            surf.blit(spr, (b.x - spr.get_width() / 2 + wob, b.y - spr.get_height() / 2 - wob))
        for p in self.pops:
            f = p.age / self.LIFE_POP
            pygame.draw.circle(surf, mix(p.base, (235, 245, 255), (1 - f) * 0.9), (p.x, p.y),
                               p.r * (1 + 0.5 * f), max(1, int(3 * (1 - f))))
        self.drops.draw(surf)
        if self.show_score and self.popped:
            from ..ui import text

            big = self.outline  # dark floor: bigger and brighter or it's lost in the grain
            text(surf, f"{self.popped} popped", (self.w - 18 * self.unit, 14 * self.unit),
                 int((40 if big else 26) * self.unit), (235, 240, 255) if big else (170, 190, 235), anchor="topright")

    # ------------------------------------------------------------------ interface
    def self_motion_near(self, x, y):
        for b in self.bubbles:
            if (b.x - x) ** 2 + (b.y - y) ** 2 < (b.r + 25) ** 2:
                return True
        return any((p.x - x) ** 2 + (p.y - y) ** 2 < (p.r * 1.6) ** 2 for p in self.pops)

    def gauges(self):
        return {"bubbles": len(self.bubbles)}

    def state(self):
        return {"bubbles": [[round(b.x), round(b.y), b.size] for b in self.bubbles], "popped": self.popped}
