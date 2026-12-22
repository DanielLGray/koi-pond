"""Follow-me bubbles: stand still and the bubbles drift over and circle round you. Move, and pop!

Bubbles wander about on their own. Anyone who stands still for a moment becomes a magnet: nearby
bubbles float over, glow a little, and orbit them, more and more of them. Step away (or run) and
every bubble circling you pops, one after another. Walking into a free bubble pops it too.
"""
from __future__ import annotations

import math

import pygame

from .bubbles import HUES, Pop, bubble_sprite
from .common import TAU, Particles, Scene, mix
from .toys import Sounds, glow, speed, still_for, walkers

RADII = (24, 33, 45)      # at 960x540: big, for small feet and hands
CALM_S = 1.0              # standing still this long makes you a bubble magnet
RUN = 120.0               # moving faster than this (px/s at 960x540) pops your bubbles
MAX_ORBIT = 12


class FBubble:
    __slots__ = ("x", "y", "vx", "vy", "size", "r", "hue", "phase", "age", "owner", "angle", "orbit",
                 "turn", "pop_at")

    def __init__(self, x, y, vx, vy, size, r, hue, phase):
        self.x, self.y, self.vx, self.vy = x, y, vx, vy
        self.size, self.r, self.hue, self.phase = size, r, hue, phase
        self.age = 0.0
        self.owner = None      # the pid of the person it circles
        self.angle = self.orbit = 0.0
        self.turn = 1.0
        self.pop_at = None     # popping is staggered, so a ring of bubbles goes pop-pop-pop


class FollowMe(Scene):
    name = "followme"
    title = "Follow-me bubbles"
    TARGET = 16

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        u = self.unit
        self.radii = [r * u for r in RADII]
        boost = float(cfg["display"]["line_scale"]) if cfg["display"]["outline"] else 1.0
        self.sprites = [[bubble_sprite(r, h / HUES, boost) for h in range(HUES)] for r in self.radii]
        self.halo = glow(70 * u, (40, 70, 110))
        self.bubbles = []
        self.pops = []
        self.drops = Particles()
        self.sounds = Sounds()
        self.counters = {"popped": 0, "joined": 0, "spawned": 0}
        for _ in range(self.TARGET):
            self._spawn(self.rng.uniform(0.1, 0.9) * self.w, self.rng.uniform(0.1, 0.9) * self.h)

    def _spawn(self, x, y, size=None, vx=None, vy=None):
        rng = self.rng
        size = rng.randrange(len(self.radii)) if size is None else size
        if vx is None:
            a = rng.uniform(0, TAU)
            vx, vy = math.cos(a) * 15 * self.unit, math.sin(a) * 15 * self.unit
        b = FBubble(x, y, vx, vy, size, self.radii[size], rng.randrange(HUES), rng.uniform(0, TAU))
        self.bubbles.append(b)
        self.count("spawned")
        return b

    def _from_edge(self):
        rng = self.rng
        side = rng.choice("lrtb")
        m = 60 * self.unit
        x = {"l": -m, "r": self.w + m}.get(side, rng.uniform(0.15, 0.85) * self.w)
        y = {"t": -m, "b": self.h + m}.get(side, rng.uniform(0.15, 0.85) * self.h)
        a = math.atan2(self.h / 2 - y, self.w / 2 - x)
        sp = 30 * self.unit
        self._spawn(x, y, vx=math.cos(a) * sp, vy=math.sin(a) * sp)

    def _pop(self, b):
        if b not in self.bubbles:
            return
        self.bubbles.remove(b)
        self.pops.append(Pop(b.x, b.y, b.r, (0, 0, 0)))
        for _ in range(8):
            a = self.rng.uniform(0, TAU)
            sp = self.rng.uniform(90, 190) * self.unit
            self.drops.add(b.x + math.cos(a) * b.r, b.y + math.sin(a) * b.r, math.cos(a) * sp, math.sin(a) * sp,
                           0.35, 2.4 * self.unit, 0.4, (220, 235, 255), (0, 0, 0), drag=3.0)
        self.sounds.play("pop", 0.8, gap=0.05)
        self.count("popped")

    # ------------------------------------------------------------------ input
    def poke(self, x, y):
        for b in self.bubbles:
            if math.hypot(b.x - x, b.y - y) < b.r + 12 * self.unit:
                self._pop(b)
                return
        if len(self.bubbles) < self.TARGET * 2:
            self._spawn(x, y, vx=0.0, vy=0.0)

    def splash(self, x, y, strength=0.6):
        if len(self.bubbles) < self.TARGET * 2:
            self._spawn(x, y)

    def mash(self):
        x, y = self.rng.uniform(0.3, 0.7) * self.w, self.rng.uniform(0.3, 0.7) * self.h
        for k in range(8):
            if len(self.bubbles) >= self.TARGET * 2:
                break
            a = k * TAU / 8
            self._spawn(x, y, vx=math.cos(a) * 110 * self.unit, vy=math.sin(a) * 110 * self.unit)
        self.count("fountains")

    # ------------------------------------------------------------------ simulation
    def update(self, dt, people, now):
        self.now = now
        u = self.unit
        people = walkers(self, people, include_pointer=True)
        here = {p.pid: p for p in people}
        calm = [p for p in people if still_for(p, now) >= CALM_S and speed(p) < 60 * u]
        circling = {}
        for b in self.bubbles:
            if b.owner is not None:
                circling[b.owner] = circling.get(b.owner, 0) + 1

        # Someone on the move: their ring of bubbles pops, one after another
        for p in people:
            if speed(p) > RUN * u and circling.get(p.pid):
                k = 0
                for b in self.bubbles:
                    if b.owner == p.pid and b.pop_at is None:
                        b.pop_at = now + 0.07 * k
                        k += 1
        for b in list(self.bubbles):
            if b.pop_at is not None and now >= b.pop_at:
                self._pop(b)

        for b in self.bubbles:
            b.age += dt
            b.phase += dt * 1.6
            if b.owner is not None and b.owner not in here:
                b.owner = None                      # they left: off it drifts
            if b.owner is not None:
                p = here[b.owner]
                b.angle += b.turn * 0.65 * dt
                tx = p.x + math.cos(b.angle) * b.orbit
                ty = p.y + math.sin(b.angle) * b.orbit + math.sin(b.phase) * 4 * u
                k = min(1.0, dt * 2.5)
                b.vx, b.vy = (tx - b.x) / max(dt, 1e-3) * k, (ty - b.y) / max(dt, 1e-3) * k
            elif b.pop_at is None:
                best, bd = None, 700 * u
                for p in calm:
                    d = math.hypot(p.x - b.x, p.y - b.y)
                    if d < bd and circling.get(p.pid, 0) < MAX_ORBIT:
                        best, bd = p, d
                if best is not None:
                    ring = best.r + 45 * u + b.r
                    if bd < ring + 25 * u:          # arrived: join the ring
                        b.owner = best.pid
                        b.angle = math.atan2(b.y - best.y, b.x - best.x)
                        b.orbit = ring + self.rng.uniform(0, 45) * u
                        b.turn = self.rng.choice((-1.0, 1.0))
                        circling[best.pid] = circling.get(best.pid, 0) + 1
                        self.count("joined")
                        self.sounds.play("twinkle", 0.6, gap=0.25)
                    else:                           # float over, gently
                        ax, ay = (best.x - b.x) / bd * 70 * u, (best.y - b.y) / bd * 70 * u
                        k = min(1.0, dt * 1.2)
                        b.vx += (ax - b.vx) * k
                        b.vy += (ay - b.vy) * k
                else:                               # wander
                    a = math.sin(b.phase * 0.31 + b.hue) * 2.0 + b.age * 0.05
                    k = min(1.0, dt * 0.5)
                    b.vx += (math.cos(a) * 16 * u - b.vx) * k
                    b.vy += (math.sin(a) * 16 * u - b.vy) * k

        # Walking into a free bubble pops it
        for p in walkers(self, people):
            if speed(p) > 50 * u:
                for b in list(self.bubbles):
                    if b.owner != p.pid and b.age > 0.6 and math.hypot(b.x - p.x, b.y - p.y) < b.r + p.r * 0.7:
                        self._pop(b)

        # Bubbles nudge each other apart; soft walls for the wanderers
        bs = self.bubbles
        for i in range(len(bs)):
            a = bs[i]
            for j in range(i + 1, len(bs)):
                c = bs[j]
                dx, dy = c.x - a.x, c.y - a.y
                lim = a.r + c.r
                if abs(dx) < lim and abs(dy) < lim:
                    d = math.hypot(dx, dy) or 1.0
                    if d < lim:
                        f = (lim - d) * 0.5
                        a.x -= dx / d * f
                        a.y -= dy / d * f
                        c.x += dx / d * f
                        c.y += dy / d * f
        m = 0.08 * min(self.w, self.h)
        for b in bs:
            b.x += b.vx * dt
            b.y += b.vy * dt
            if b.owner is None and b.age > 3:
                if b.x < m:
                    b.vx += (m - b.x) * dt
                elif b.x > self.w - m:
                    b.vx -= (b.x - self.w + m) * dt
                if b.y < m:
                    b.vy += (m - b.y) * dt
                elif b.y > self.h - m:
                    b.vy -= (b.y - self.h + m) * dt
        far = 200 * u
        self.bubbles = [b for b in bs if -far < b.x < self.w + far and -far < b.y < self.h + far]
        if len(self.bubbles) < self.TARGET and self.rng.random() < dt * 1.2:
            self._from_edge()
        for pop in self.pops:
            pop.age += dt
        self.pops = [p for p in self.pops if p.age < 0.28]
        self.drops.update(dt)

    # ------------------------------------------------------------------ drawing
    def draw(self, surf):
        surf.fill((0, 0, 0) if self.minimal else (8, 10, 26))
        t = self.now
        for b in self.bubbles:
            if b.owner is not None:     # a soft glow round the ones circling someone
                surf.blit(self.halo, (b.x - self.halo.get_width() / 2, b.y - self.halo.get_height() / 2),
                          special_flags=pygame.BLEND_ADD)
        for b in self.bubbles:
            spr = self.sprites[b.size][(b.hue + int(t * 1.5 + b.phase)) % HUES]
            surf.blit(spr, (b.x - spr.get_width() / 2, b.y - spr.get_height() / 2))
        for p in self.pops:
            f = p.age / 0.28
            pygame.draw.circle(surf, mix((0, 0, 0), (235, 245, 255), (1 - f) * 0.9), (p.x, p.y), p.r * (1 + 0.5 * f),
                               max(1, int(3 * (1 - f))))
        self.drops.draw(surf)

    # ------------------------------------------------------------------ interface
    def self_motion_near(self, x, y):
        return any((b.x - x) ** 2 + (b.y - y) ** 2 < (b.r + 25) ** 2 for b in self.bubbles)

    def gauges(self):
        return {"bubbles": len(self.bubbles), "circling": sum(1 for b in self.bubbles if b.owner is not None)}

    def state(self):
        return {"bubbles": [[round(b.x), round(b.y), b.size, b.owner] for b in self.bubbles]}
