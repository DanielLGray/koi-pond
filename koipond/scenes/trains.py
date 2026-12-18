"""Trains: two railway lines cross the floor and trains come through now and then.

* Steam trains puff smoke, freight trains rumble, and expresses glide.
* Stand on the track and a train brakes, sounds its horn and waits for you to step off.
* The two lines cross at a diamond, with signals: one train goes and the other waits at red.
* A road crosses one line, and its lights flash and gates come down as a train approaches.
"""
from __future__ import annotations

import math

import numpy as np
import pygame

from .common import Particles, Path, Scene, edge_fade, local, lw, mix, noise, poly, rect_poly, to_surface

LINE_A = [(-0.14, 0.64), (0.10, 0.62), (0.30, 0.50), (0.52, 0.52), (0.72, 0.68), (0.90, 0.66), (1.14, 0.58)]
LINE_B = [(0.40, -0.18), (0.43, 0.10), (0.52, 0.32), (0.50, 0.62), (0.58, 0.90), (0.64, 1.18)]
ROAD_X = 0.17          # the road with the level crossing, as a fraction of the width

COACH_COLORS = [(186, 52, 46), (52, 140, 84), (66, 104, 186), (186, 140, 56)]  # bright: it's a projector
FREIGHT = ["boxcar", "tanker", "hopper", "logs", "boxcar"]


class Train:
    _ids = 0

    def __init__(self, line, direction, cars, vmax):
        Train._ids += 1
        self.id = Train._ids
        self.line = line              # index into Trains.lines
        self.dir = direction          # +1 or -1 along the path
        self.cars = cars              # list of (kind, length, colour)
        self.vmax = vmax
        self.v = vmax
        self.s = 0.0                  # position of the front
        self.gap = 4.0
        self.length = sum(c[1] for c in cars) + self.gap * (len(cars) - 1)
        self.horn = 0.0               # seconds of horn left
        self.horn_next = 0.0
        self.waiting = False
        self.why = ""
        self.held = False             # stopped at a red signal (counted once)
        self.puff = 0.0

    def span(self):
        a, b = self.s, self.s - self.dir * self.length
        return (min(a, b), max(a, b))


class Trains(Scene):
    name = "trains"
    title = "Trains"

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        tc = cfg["trains"]
        u = self.unit
        self.freq = float(tc["frequency"])
        self.max_cars = int(tc["max_cars"])
        self.speed = float(tc["speed"])
        self.lines = [Path([(x * self.w, y * self.h) for x, y in pts], step=3.0) for pts in (LINE_A, LINE_B)]
        self.gauge = 8 * u            # half the distance between the rails
        self.car_w = 22 * u
        A, B = self.lines
        d = (A.xs[:, None] - B.xs[None, :]) ** 2 + (A.ys[:, None] - B.ys[None, :]) ** 2
        i, j = np.unravel_index(int(np.argmin(d)), d.shape)
        self.diamond = (float(A.s[i]), float(B.s[j]))
        self.diamond_xy = (float(A.xs[i]), float(A.ys[i]))
        self.block = 34 * u           # half-length of the diamond's protected stretch
        self.owner = None             # train holding the diamond
        self.road_x = ROAD_X * self.w
        self.cross_s = float(A.s[int(np.argmin(np.abs(A.xs - self.road_x)))])
        self.crossing_on = False
        self.gate = 0.0               # 0 = up, 1 = down
        self.flash = 0.0
        self.bg = self._background()
        self.trains = []
        self.smoke = Particles()
        self.next_train = [2.0, 9.0]
        self.rush = 1.0               # the mouse wheel speeds every train up or down
        self.horns = []               # (x, y, angle, age)
        self.counters = {"trains": 0, "horns": 0, "signal_waits": 0, "crossing_closures": 0}

    # ------------------------------------------------------------------ scenery
    def _background(self):
        u = self.unit
        w, h = self.w, self.h
        rng = np.random.default_rng(self.rng.randrange(1 << 30))
        img = np.zeros((h, w, 3), np.float32)
        m = self.minimal  # dark floor: no ground, a lit track bed, bright rails
        img[...] = np.array([24, 32, 20], np.float32) * (0.0 if m else 1.0)
        img *= (0.75 + 0.45 * noise(w, h, 9, rng))[..., None]
        surf = to_surface(edge_fade(img, 0.04))
        for _ in range(0 if m else 500):  # grass tufts
            x, y = rng.uniform(0, w), rng.uniform(0, h)
            c = (int(rng.uniform(26, 44)), int(rng.uniform(44, 64)), int(rng.uniform(22, 32)))
            pygame.draw.ellipse(surf, c, (x, y, rng.uniform(3, 8) * u, rng.uniform(2, 5) * u))

        # Ballast and sleepers for both lines
        for p in self.lines:
            for x, y in p.polyline(every=2):
                pygame.draw.circle(surf, (104, 100, 94) if m else (62, 58, 54), (x, y), 21 * u)
            for _ in range(int(p.length / 2)):
                s = rng.uniform(0, p.length)
                x, y, _ = p.offset(s, rng.uniform(-19, 19) * u)
                v = int(rng.uniform(80, 140) if m else rng.uniform(50, 95))
                surf.set_at((int(x), int(y)), (v, v - 4, v - 8))
            s = 0.0
            while s < p.length:
                x, y, a = p.at(s)
                pygame.draw.polygon(surf, (176, 132, 88) if m else (84, 58, 38), rect_poly(x, y, 5 * u, 30 * u, a))
                s += 13 * u

        # The road, drawn over the ballast but under the rails (a level crossing)
        rw = 32 * u
        rx = self.road_x
        pygame.draw.rect(surf, (90, 90, 96) if m else (42, 42, 46), (rx - rw, 0, rw * 2, h))
        for side in (-1, 1):
            pygame.draw.line(surf, (235, 235, 235) if m else (140, 140, 140),
                             (rx + side * (rw - 3 * u), 0), (rx + side * (rw - 3 * u), h), lw(self, 2))
        y = 0.0
        while y < h:
            pygame.draw.line(surf, (250, 210, 70) if m else (170, 150, 60), (rx, y), (rx, y + 14 * u), lw(self, 2))
            y += 30 * u
        cx, cy, _ = self.lines[0].at(self.cross_s)
        for side in (-1, 1):  # stop lines either side of the crossing
            yy = cy + side * 46 * u
            pygame.draw.line(surf, (200, 200, 200), (rx - rw + 4 * u, yy), (rx + rw - 4 * u, yy), max(2, int(3 * u)))

        # Rails on top
        for p in self.lines:
            for side in (-1, 1):
                if not m:
                    pygame.draw.lines(surf, (36, 34, 32), False, p.polyline(side * (self.gauge + 2 * u), 2), 1)
                pygame.draw.lines(surf, (232, 232, 240) if m else (158, 158, 166), False,
                                  p.polyline(side * self.gauge, 2), max(2, int(3 * u), lw(self, 1.6)))
        # Signal posts at the diamond, and crossing posts at the road
        for line, sd in ((0, self.diamond[0]), (1, self.diamond[1])):
            for direction in (1, -1):
                x, y = self._signal_xy(line, direction)
                pygame.draw.circle(surf, (20, 20, 20), (x, y), 7 * u)
        for x, y in self._crossing_posts():
            pygame.draw.circle(surf, (30, 30, 30), (x, y), 6 * u)
        return surf

    def _signal_xy(self, line, direction):
        p = self.lines[line]
        s = self.diamond[line] - direction * (self.block + 40 * self.unit)
        x, y, _ = p.offset(s, -direction * 22 * self.unit)  # on the driver's right
        return x, y

    def _crossing_posts(self):
        cx, cy, _ = self.lines[0].at(self.cross_s)
        rw = 32 * self.unit
        return [(self.road_x - rw - 8 * self.unit, cy - 40 * self.unit), (self.road_x + rw + 8 * self.unit, cy + 40 * self.unit)]

    # ------------------------------------------------------------------ trains
    def _make_train(self, line):
        rng = self.rng
        u = self.unit
        kind = rng.choice(["steam", "steam", "freight", "freight", "express"])
        n = rng.randint(2, max(2, self.max_cars - 1))
        if kind == "steam":
            cars = [("steam", 62 * u, (64, 64, 72)), ("tender", 38 * u, (64, 64, 72))]
            col = rng.choice(COACH_COLORS)
            cars += [("coach", 56 * u, col) for _ in range(min(n, 4))]
            vmax = rng.uniform(70, 95)
        elif kind == "freight":
            cars = [("diesel", 60 * u, rng.choice([(222, 168, 40), (44, 92, 172), (190, 50, 40)]))]
            for _ in range(n):
                k = rng.choice(FREIGHT)
                col = {"boxcar": rng.choice([(168, 96, 52), (150, 64, 52), (90, 128, 90)]), "tanker": (178, 184, 190),
                       "hopper": (96, 96, 104), "logs": (110, 82, 56)}[k]
                cars.append((k, 50 * u, col))
            cars.append(("caboose", 40 * u, (170, 40, 30)))
            vmax = rng.uniform(60, 80)
        else:
            cars = [("power", 70 * u, (232, 232, 236))]
            cars += [("express", 60 * u, (220, 222, 228)) for _ in range(min(n, 4))]
            cars.append(("power_rear", 70 * u, (232, 232, 236)))
            vmax = rng.uniform(110, 135)
        t = Train(line, rng.choice((1, -1)), cars, vmax * u * self.speed)
        p = self.lines[line]
        t.s = -10 * u if t.dir > 0 else p.length + 10 * u
        self.count("trains")
        return t

    def poke(self, x, y):
        for t in self.trains:
            t.horn = max(t.horn, 1.5)

    def _nearest_line(self, x, y):
        return min((0, 1), key=lambda i: self.lines[i].nearest(x, y)[2])

    def _call(self, line):
        """Send a train down this line soon (if it's free)."""
        if not any(t.line == line for t in self.trains):
            self.next_train[line] = min(self.next_train[line], 0.3)
            self.count("called")

    def _honk(self, x, y):
        near = [t for t in self.trains if t.cars]
        if not near:
            self._call(self._nearest_line(x, y))
            return
        best = min(near, key=lambda t: math.hypot(*(a - b for a, b in zip(self.lines[t.line].at(t.s)[:2], (x, y)))))
        if best.horn <= 0:
            self.count("horns")
        best.horn = max(best.horn, 1.2)

    def press(self, x, y, button):
        if button == 1:     # the nearest train sounds its horn (or one is called if the lines are empty)
            self._honk(x, y)
        elif button == 3:   # call a train down the nearest line
            self._call(self._nearest_line(x, y))
        else:
            self.poke(x, y)

    def scroll(self, x, y, dy):
        self.rush = max(0.4, min(2.5, self.rush * (1.12 ** dy)))
        self.say(f"Train speed x{self.rush:.1f}")

    def splash(self, x, y, strength=0.6):
        self._honk(x, y)

    def mash(self):
        self.poke(0, 0)
        self._call(0)
        self._call(1)
        self.count("mashes")

    # ------------------------------------------------------------------ simulation
    def update(self, dt, people, now):
        self.now = now
        u = self.unit
        acc, brake = 30 * u * self.speed * max(1.0, self.rush), 90 * u * self.speed

        for line in (0, 1):
            self.next_train[line] -= dt
            if self.next_train[line] <= 0 and not any(t.line == line for t in self.trains):
                self.trains.append(self._make_train(line))
                self.next_train[line] = self.rng.uniform(8, 22) / self.freq

        # The diamond: who holds it, who must wait at red
        for t in self.trains:
            t.waiting = False
            t.why = ""
        for t in self.trains:
            sd = self.diamond[t.line]
            lo, hi = sd - self.block, sd + self.block
            a, b = t.span()
            occupies = a < hi and b > lo
            entry = sd - t.dir * self.block
            to_entry = (entry - t.s) * t.dir
            approaching = 0 < to_entry < (t.v * t.v) / (2 * brake) + 90 * u
            wants = occupies or approaching
            if wants and self.owner is None:
                self.owner = t
            elif self.owner is t and not wants:
                self.owner = None
        for t in self.trains:
            target = t.vmax * self.rush
            sd = self.diamond[t.line]
            entry = sd - t.dir * self.block
            to_entry = (entry - t.s) * t.dir
            if self.owner is not None and self.owner is not t and 0 < to_entry < 400 * u:
                stop = max(0.0, to_entry - 14 * u)
                target = min(target, math.sqrt(2 * brake * stop))
                t.why = "signal"
                t.waiting = True
                if t.v < 1 and not t.held:
                    self.count("signal_waits")
                t.held = t.v < 1
            else:
                t.held = False
            # People on the line ahead: brake, sound the horn, wait
            p_line = self.lines[t.line]
            for p in people:
                s_p, lat, dist = p_line.nearest(p.x, p.y)
                if dist < self.gauge + 16 * u + p.r * 0.6:
                    ahead = (s_p - t.s) * t.dir
                    if -10 * u < ahead < 320 * u:
                        stop = max(0.0, ahead - p.r - 26 * u)
                        target = min(target, math.sqrt(2 * brake * stop))
                        if t.horn <= 0:
                            self.count("horns")
                        t.horn = max(t.horn, 0.8)
                        t.waiting = True
                        t.why = "person"
            dv = target - t.v
            t.v = max(0.0, t.v + max(-brake * dt * (3.0 if target < 1 else 1.0), min(acc * dt, dv)))
            t.s += t.dir * t.v * dt
            # Horn arcs from the front
            if t.horn > 0:
                t.horn -= dt
                t.horn_next -= dt
                if t.horn_next <= 0:
                    x, y, a = p_line.at(t.s)
                    if t.dir < 0:
                        a += math.pi
                    self.horns.append([x, y, a, 0.0])
                    t.horn_next = 0.35
            # Smoke from steam engines
            if t.cars[0][0] == "steam":
                t.puff -= dt * (0.4 + t.v / (60 * u))  # chuffs faster as it speeds up
                if t.puff <= 0:
                    t.puff = 0.3
                    x, y, a = self._car_pose(t, 0)
                    sx, sy = local(x, y, a, t.cars[0][1] * 0.34, 0)
                    bg = self._bg_at(sx, sy)
                    back = a + math.pi  # smoke drifts back over the train, then off to the side
                    sp = self.rng.uniform(4, 10) * u
                    self.smoke.add(sx, sy, math.cos(back) * sp + 4 * u, math.sin(back) * sp - 3 * u,
                                   self.rng.uniform(1.0, 1.6), 3 * u, 11 * u, (210, 210, 216), bg, drag=0.3)
        # Gone off the far end?
        keep = []
        for t in self.trains:
            p = self.lines[t.line]
            tail = t.s - t.dir * t.length
            if (t.dir > 0 and tail > p.length + 20 * self.unit) or (t.dir < 0 and tail < -20 * self.unit):
                if self.owner is t:
                    self.owner = None
                continue
            keep.append(t)
        self.trains = keep

        # Level crossing on line A
        on = False
        for t in self.trains:
            if t.line == 0:
                ahead = (self.cross_s - t.s) * t.dir
                if -t.length - 30 * u < ahead < 300 * u:
                    on = True
        if on and not self.crossing_on:
            self.count("crossing_closures")
        self.crossing_on = on
        self.flash += dt
        self.gate += (dt / 1.6) if on else -(dt / 1.6)
        self.gate = max(0.0, min(1.0, self.gate))

        self.smoke.update(dt)
        for hn in self.horns:
            hn[3] += dt
        self.horns = [hn for hn in self.horns if hn[3] < 0.9]

    def _car_pose(self, t, i):
        p = self.lines[t.line]
        off = sum(c[1] for c in t.cars[:i]) + t.gap * i + t.cars[i][1] / 2
        sc = t.s - t.dir * off
        half = t.cars[i][1] * 0.35
        fx, fy, _ = p.at(sc + t.dir * half)
        rx, ry, _ = p.at(sc - t.dir * half)
        return (fx + rx) / 2, (fy + ry) / 2, math.atan2(fy - ry, fx - rx)

    def _bg_at(self, x, y):
        c = self.bg.get_at((int(min(self.w - 1, max(0, x))), int(min(self.h - 1, max(0, y)))))
        return (c[0], c[1], c[2])

    # ------------------------------------------------------------------ drawing
    def draw(self, surf):
        surf.blit(self.bg, (0, 0))
        u = self.unit
        # Diamond signals
        for line in (0, 1):
            ok = self.owner is None or self.owner.line == line
            for direction in (1, -1):
                x, y = self._signal_xy(line, direction)
                pygame.draw.circle(surf, (40, 230, 90) if ok else (240, 40, 30), (x, y), 4 * u)
        for t in self.trains:
            for i in range(len(t.cars)):
                self._draw_car(surf, t, i)
        self.smoke.draw(surf, 0.6)
        for x, y, a, age in self.horns:  # sound waves from the horn
            r = (14 + age * 80) * u
            col = mix(self._bg_at(x, y), (255, 220, 90), 1.0 - age / 0.9)
            pts = [local(x, y, a, math.cos(b) * r, math.sin(b) * r) for b in np.linspace(-0.6, 0.6, 7)]
            pygame.draw.lines(surf, col, False, pts, max(1, int(2 * u)))
        self._draw_crossing(surf)

    def _draw_car(self, surf, t, i):
        u = self.unit
        kind, L, col = t.cars[i]
        x, y, a = self._car_pose(t, i)
        W = self.car_w
        if self.outline:  # pale rim so even dark cars read on a dark floor
            r = lw(self, 1.2)
            poly(surf, (235, 235, 235), rect_poly(x, y, L + 2 * r, W + 2 * r, a), self.aa)
        else:
            pygame.draw.polygon(surf, (8, 10, 8), rect_poly(x + 3 * u, y + 4 * u, L, W, a))
        poly(surf, col, rect_poly(x, y, L, W, a), self.aa)
        if kind == "steam":
            pygame.draw.polygon(surf, (40, 40, 46), rect_poly(x, y, L * 0.6, W * 0.66, a, dx=L * 0.14))
            pygame.draw.polygon(surf, (196, 44, 40), rect_poly(x, y, L * 0.3, W, a, dx=-L * 0.34))
            pygame.draw.circle(surf, (214, 176, 80), local(x, y, a, L * 0.04, 0), W * 0.16)
            pygame.draw.circle(surf, (12, 12, 12), local(x, y, a, L * 0.34, 0), W * 0.2)
            nose = [local(x, y, a, L / 2 + 6 * u, 0), local(x, y, a, L / 2, W * 0.45), local(x, y, a, L / 2, -W * 0.45)]
            pygame.draw.polygon(surf, (150, 30, 30), nose)
            pygame.draw.circle(surf, (255, 232, 150), local(x, y, a, L / 2 - 2 * u, 0), 3 * u)
        elif kind == "tender":
            pygame.draw.polygon(surf, (24, 24, 24), rect_poly(x, y, L - 8 * u, W - 8 * u, a))
        elif kind in ("coach", "express"):
            roof = (150, 150, 158) if kind == "coach" else (196, 198, 204)
            pygame.draw.polygon(surf, roof, rect_poly(x, y, L - 6 * u, W - 7 * u, a))
            stripe = (30, 30, 34) if kind == "coach" else (60, 70, 90)
            for side in (-1, 1):
                for k in range(5):
                    d0 = -L * 0.4 + k * L * 0.17
                    pygame.draw.line(surf, stripe, local(x, y, a, d0, side * W * 0.42),
                                     local(x, y, a, d0 + L * 0.12, side * W * 0.42), max(1, int(2 * u)))
        elif kind in ("power", "power_rear"):
            f = 1 if kind == "power" else -1
            pygame.draw.polygon(surf, (200, 30, 36), rect_poly(x, y, L * 0.3, W, a, dx=f * L * 0.35))
            pygame.draw.polygon(surf, (40, 50, 70), rect_poly(x, y, L * 0.08, W * 0.8, a, dx=f * L * 0.24))
            if f > 0:
                pygame.draw.circle(surf, (255, 232, 150), local(x, y, a, L / 2 - 2 * u, 0), 3 * u)
        elif kind == "diesel":
            pygame.draw.polygon(surf, mix(col, (0, 0, 0), 0.3), rect_poly(x, y, L - 8 * u, W - 9 * u, a))
            pygame.draw.polygon(surf, (30, 36, 44), rect_poly(x, y, L * 0.12, W * 0.8, a, dx=L * 0.34))
            for d in (-0.15, -0.32):
                pygame.draw.circle(surf, (40, 40, 44), local(x, y, a, L * d, 0), W * 0.22)
            pygame.draw.circle(surf, (255, 232, 150), local(x, y, a, L / 2 - 2 * u, 0), 3 * u)
        elif kind == "boxcar":
            for k in range(1, 5):
                d = -L / 2 + k * L / 5
                pygame.draw.line(surf, mix(col, (0, 0, 0), 0.35), local(x, y, a, d, -W / 2), local(x, y, a, d, W / 2), 1)
        elif kind == "tanker":
            pygame.draw.polygon(surf, (110, 114, 120), rect_poly(x, y, L - 6 * u, W * 0.5, a))
            pygame.draw.circle(surf, (190, 194, 200), (x, y), W * 0.22)
        elif kind == "hopper":
            pygame.draw.polygon(surf, (14, 14, 14), rect_poly(x, y, L - 8 * u, W - 8 * u, a))
        elif kind == "logs":
            for off in (-W * 0.25, 0, W * 0.25):
                pygame.draw.line(surf, (128, 86, 48), local(x, y, a, -L * 0.45, off), local(x, y, a, L * 0.45, off),
                                 max(2, int(W * 0.22)))
        elif kind == "caboose":
            pygame.draw.polygon(surf, (120, 26, 22), rect_poly(x, y, L * 0.4, W * 0.7, a))
            pygame.draw.circle(surf, (255, 60, 40), local(x, y, a, -L / 2 + 3 * u, 0), 2.5 * u)  # tail lamp
        if i:  # coupling to the car in front
            fx, fy = local(x, y, a, L / 2, 0)
            pygame.draw.line(surf, (20, 20, 20), (fx, fy), local(x, y, a, L / 2 + t.gap + 1, 0), 2)

    def _draw_crossing(self, surf):
        u = self.unit
        on = self.crossing_on
        blink = int(self.flash * 3) % 2
        rw = 32 * u
        for k, (px, py) in enumerate(self._crossing_posts()):
            for j in (-1, 1):
                lit = on and (j > 0) == bool(blink)
                pygame.draw.circle(surf, (255, 40, 30) if lit else (60, 16, 14), (px + j * 6 * u, py), 4 * u)
            # Gate arm: a short stub when up, across the lane when down
            side = 1 if k == 0 else -1
            length = 10 * u + self.gate * (rw * 1.05)
            x0, y0 = px + side * 6 * u, py + (-1 if k == 0 else 1) * 8 * u
            segs = 6
            for sgi in range(segs):
                a0 = x0 + side * length * sgi / segs
                a1 = x0 + side * length * (sgi + 1) / segs
                pygame.draw.line(surf, (230, 230, 230) if sgi % 2 else (210, 40, 36), (a0, y0), (a1, y0), max(2, int(4 * u)))

    # ------------------------------------------------------------------ interface
    def self_motion_near(self, x, y):
        for t in self.trains:
            for i in range(len(t.cars)):
                cx, cy, _ = self._car_pose(t, i)
                if (cx - x) ** 2 + (cy - y) ** 2 < (t.cars[i][1] * 0.6 + 10) ** 2:
                    return True
        return any((p[0] - x) ** 2 + (p[1] - y) ** 2 < (p[7] + 10) ** 2 for p in self.smoke.items)

    def gauges(self):
        return {"trains": len(self.trains), "waiting": sum(1 for t in self.trains if t.waiting)}

    def state(self):
        return {"trains": [{"line": t.line, "dir": t.dir, "s": round(t.s), "v": round(t.v), "cars": len(t.cars),
                            "kind": t.cars[0][0], "waiting": t.why} for t in self.trains],
                "diamond_owner": self.owner.id if self.owner else None, "crossing": self.crossing_on}
