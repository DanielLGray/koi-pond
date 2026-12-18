"""Race track: little race cars lap a circuit painted on the floor.

Cars brake for corners, follow and overtake each other, and treat people as obstacles.
If you stand on one side of the track they steer around you. Block the whole track and
they queue up behind you. Stomp on a car and it spins out. A start-light sequence opens
the race and a leaderboard in the infield keeps count of laps.
"""
from __future__ import annotations

import math

import numpy as np
import pygame

from .common import Particles, Path, Scene, edge_fade, local, lw, mix, noise, to_surface

# Control points as fractions of the canvas (a flowing circuit with a hairpin and an S-bend)
CIRCUIT = [(0.10, 0.50), (0.13, 0.24), (0.28, 0.13), (0.47, 0.18), (0.58, 0.36), (0.69, 0.21),
           (0.86, 0.15), (0.91, 0.40), (0.83, 0.62), (0.88, 0.83), (0.70, 0.88), (0.52, 0.72),
           (0.36, 0.86), (0.17, 0.80)]
COLORS = [(220, 40, 40), (40, 110, 230), (250, 200, 30), (40, 190, 90), (240, 120, 30), (200, 60, 200),
          (230, 230, 230), (40, 200, 210), (150, 90, 40), (120, 120, 255), (255, 120, 160), (90, 90, 90)]


def car_sprite(L, W, color, shadow=False, rim=0):
    pad = 2 + rim
    s = pygame.Surface((int(L + 2 * pad), int(W + 2 * pad)), pygame.SRCALPHA)
    o = pad
    if shadow:
        pygame.draw.rect(s, (0, 0, 0, 90), (o, o + W * 0.08, L, W * 0.84), border_radius=int(W * 0.3))
        return s
    if rim:  # a pale halo round the whole car (wheels and wings included) for dark floors
        halo = (235, 235, 235)
        pygame.draw.rect(s, halo, (o - rim, o - rim, L + 2 * rim, W + 2 * rim), border_radius=int(W * 0.3))
        pygame.draw.rect(s, (24, 24, 26), (o, o, L, W), border_radius=int(W * 0.25))
    dark = mix(color, (0, 0, 0), 0.45)
    tyre = (22, 22, 24)
    tw, th = L * 0.2, W * 0.24
    for fx in (0.12, 0.66):  # wheels stick out (open-wheel racer)
        for fy in (0.0, 1.0 - th / W):
            pygame.draw.rect(s, tyre, (o + L * fx, o + fy * W, tw, th), border_radius=2)
    pygame.draw.rect(s, dark, (o, o + W * 0.12, L * 0.08, W * 0.76))                 # rear wing
    pygame.draw.rect(s, dark, (o + L * 0.9, o + W * 0.1, L * 0.1, W * 0.8))          # front wing
    body = [(o + L * 0.06, o + W * 0.28), (o + L * 0.6, o + W * 0.22), (o + L * 0.92, o + W * 0.4),
            (o + L * 0.92, o + W * 0.6), (o + L * 0.6, o + W * 0.78), (o + L * 0.06, o + W * 0.72)]
    pygame.draw.polygon(s, color, body)
    pygame.draw.line(s, mix(color, (255, 255, 255), 0.45), (o + L * 0.1, o + W * 0.5), (o + L * 0.9, o + W * 0.5),
                     max(1, int(W * 0.1)))
    pygame.draw.ellipse(s, (25, 25, 30), (o + L * 0.36, o + W * 0.34, L * 0.22, W * 0.32))  # cockpit
    pygame.draw.circle(s, mix(color, (255, 255, 255), 0.6), (o + L * 0.44, o + W * 0.5), W * 0.11)  # helmet
    return s


class Car:
    def __init__(self, idx, color, s, lane, vmax):
        self.idx = idx
        self.color = color
        self.s = s
        self.lane = lane            # current lateral offset (px, + = left)
        self.target_lane = lane
        self.v = 0.0
        self.vmax = vmax
        self.skill = 1.0            # how fast it takes corners
        self.laps = 0
        self.spin = 0.0             # seconds of spin-out left
        self.spin_angle = 0.0
        self.blocked = False
        self.halted = False         # stopped for a person (counted once)
        self.boost = 0.0            # seconds of turbo left (a click or a key)
        self.cache = {}
        self.x = self.y = self.a = 0.0


class Race(Scene):
    name = "race"
    title = "Race track"
    CONE_SECONDS = 90.0

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        rc = cfg["race"]
        u = self.unit
        self.path = Path([(x * self.w, y * self.h) for x, y in CIRCUIT], closed=True, step=3.0)
        self.hw = 52 * u                      # half the road width
        self.lanes = (self.hw * 0.45, -self.hw * 0.45)
        self.car_l, self.car_w = 44 * u, 21 * u
        self.speed = float(rc["speed"])
        self.show_board = bool(rc["leaderboard"])
        self._limits()
        self.bg = self._background()
        self.marks = self.bg.copy()           # skid marks are drawn onto this and slowly fade
        self.fade_marks = 0.0
        self.sprites = []
        self.cars = []
        n = int(rc["cars"])
        L = self.path.length
        for i in range(n):
            col = COLORS[i % len(COLORS)]
            # Grid: staggered two by two behind the start line
            car = Car(i, col, (L - 30 * u - (i // 2) * self.car_l * 1.7 - (i % 2) * self.car_l * 0.6) % L,
                      self.lanes[i % 2], (300 + self.rng.uniform(-25, 25)) * u)
            car.skill = self.rng.uniform(0.9, 1.06)
            self.cars.append(car)
            rim = lw(self, 1.2) if self.outline else 0
            self.sprites.append((car_sprite(self.car_l, self.car_w, col, rim=rim),
                                 car_sprite(self.car_l, self.car_w, col, True, rim)))
        self.lights = 0.0                     # start-light sequence clock
        self.started = False
        self.cones = []                       # [x, y, s, lat] traffic cones from right clicks
        self.sparks = Particles()
        self.counters = {"laps": 0, "overtakes": 0, "spins": 0, "dodges": 0, "stops_for_people": 0}

    # ------------------------------------------------------------------ track
    def _limits(self):
        """Corner speed limits, with braking zones worked backwards from each corner."""
        p = self.path
        a_lat = 260.0 * self.unit
        brake = 330.0 * self.unit
        lim = np.sqrt(a_lat / np.maximum(p.curv, 1e-4))
        lim = np.minimum(lim, 400 * self.unit)
        for _ in range(2):  # twice round so braking zones wrap past the start line
            for i in range(p.n - 1, -1, -1):
                nxt = lim[(i + 1) % p.n]
                lim[i] = min(lim[i], math.sqrt(nxt * nxt + 2 * brake * p.step))
        self.vlim = lim

    def _background(self):
        p, u = self.path, self.unit
        w, h = self.w, self.h
        rng = np.random.default_rng(self.rng.randrange(1 << 30))
        # Grass with mowing stripes
        xx = np.arange(w)[None, :].astype(np.float32)
        stripes = (np.sin(xx / (38 * u) * math.pi) > 0).astype(np.float32)
        img = np.zeros((h, w, 3), np.float32)
        img[...] = np.array([18, 46, 22], np.float32) * (0.0 if self.minimal else 1.0)
        img *= (0.85 + 0.12 * stripes)[..., None]
        img *= (0.8 + 0.35 * noise(w, h, 10, rng))[..., None]
        surf = to_surface(edge_fade(img, 0.04))

        # Trees and tyre stacks on the grass, away from the track
        for _ in range(0 if self.minimal else 60):
            x, y = rng.uniform(0.03, 0.97) * w, rng.uniform(0.05, 0.95) * h
            if p.nearest(x, y)[2] < self.hw + 40 * u:
                continue
            r = rng.uniform(10, 22) * u
            pygame.draw.circle(surf, (8, 22, 10), (x + r * 0.35, y + r * 0.45), r)
            pygame.draw.circle(surf, (24, 70, 32), (x, y), r)
            pygame.draw.circle(surf, (34, 90, 42), (x - r * 0.25, y - r * 0.3), r * 0.55)

        pts = p.polyline(every=2)
        # Run-off (grey border), asphalt, then markings
        # On a dark floor the road is lit (so it shows as a lighter band) and the rest stays black
        road = (96, 98, 104) if self.minimal else (44, 46, 50)
        if not self.minimal:
            for x, y in pts:
                pygame.draw.circle(surf, (78, 80, 84), (x, y), self.hw + 6 * u)
        for x, y in pts:
            pygame.draw.circle(surf, road, (x, y), self.hw)
        edge = (240, 240, 240) if self.minimal else (200, 200, 200)
        for side in (1, -1):
            pygame.draw.lines(surf, edge, True, p.polyline(side * (self.hw - 4 * u), 2), max(2, lw(self, 2)))
        # Kerbs (red/white) on the outside of corners
        k = int(10 * u / p.step) or 1
        for i in range(0, p.n, k):
            c = p.curv[i]
            if c < 0.0045 / u:
                continue
            da = (p.angle[(i + 3) % p.n] - p.angle[i - 3] + math.pi) % (2 * math.pi) - math.pi
            side = -1 if da > 0 else 1  # outside of the bend
            s0, s1 = p.s[i], p.s[i] + k * p.step
            a = p.offset(s0, side * (self.hw + 1 * u))
            b = p.offset(s1, side * (self.hw + 1 * u))
            c2 = p.offset(s1, side * (self.hw - 7 * u))
            d = p.offset(s0, side * (self.hw - 7 * u))
            col = (200, 40, 40) if (i // k) % 2 else (225, 225, 225)
            pygame.draw.polygon(surf, col, [a[:2], b[:2], c2[:2], d[:2]])
        # Dashed centre line
        dash = max(1, int(16 * u / p.step))   # (tiny pictures: at least one sample)
        for i in range(0, p.n - dash, dash * 2):
            pygame.draw.line(surf, (200, 200, 200) if self.minimal else (120, 120, 120),
                             (p.xs[i], p.ys[i]), (p.xs[i + dash], p.ys[i + dash]), lw(self, 1))
        # Chequered start/finish line at s = 0
        cells = 8
        cw = 2 * self.hw / cells
        for row in range(2):
            for c in range(cells):
                col = (235, 235, 235) if (row + c) % 2 else (20, 20, 20)
                s0 = row * cw
                lat0 = -self.hw + c * cw
                quad = [p.offset(s0, lat0)[:2], p.offset(s0 + cw, lat0)[:2],
                        p.offset(s0 + cw, lat0 + cw)[:2], p.offset(s0, lat0 + cw)[:2]]
                pygame.draw.polygon(surf, col, quad)
        return surf

    # ------------------------------------------------------------------ interaction
    def _obstacles(self, people):
        """People on the track as (s, lateral, radius), plus spin-outs for stomped cars."""
        # Cones are picked up again after a while, so a forgotten roadblock can't stop the race for good
        self.cones = [c for c in self.cones if self.now - c[4] < self.CONE_SECONDS]
        obs = [(c[2], c[3], 12 * self.unit) for c in self.cones]
        for p in people:
            s, lat, dist = self.path.nearest(p.x, p.y)
            if dist < self.hw + p.r * 0.6:
                obs.append((s, lat, p.r * 0.75))
            speed = math.hypot(p.vx, p.vy)
            if speed > 80 * self.unit:
                for car in self.cars:
                    if car.spin <= 0 and math.hypot(car.x - p.x, car.y - p.y) < p.r * 0.7 + self.car_l * 0.35:
                        car.spin = 1.1
                        car.v *= 0.5
                        self.count("spins")
        return obs

    def poke(self, x, y):
        best = min(self.cars, key=lambda c: math.hypot(c.x - x, c.y - y), default=None)
        if best and best.spin <= 0:
            best.spin = 1.1
            self.count("spins")

    def _boost(self, car):
        if car.spin <= 0:
            car.boost = 1.8
            self.count("boosts")

    def press(self, x, y, button):
        if button == 1:     # turbo for the car nearest the pointer
            best = min(self.cars, key=lambda c: math.hypot(c.x - x, c.y - y), default=None)
            if best:
                self._boost(best)
        elif button == 3:   # put down (or pick up) a traffic cone
            for c in self.cones:
                if math.hypot(c[0] - x, c[1] - y) < 30 * self.unit:
                    self.cones.remove(c)
                    return
            s, lat, dist = self.path.nearest(x, y)
            if dist < self.hw * 1.3:
                lat = max(-self.hw * 0.8, min(self.hw * 0.8, lat))
                cx, cy, _ = self.path.offset(s, lat)
                self.cones.append([cx, cy, s, lat, self.now])
                self.cones = self.cones[-6:]
                self.count("cones")
        else:
            self.poke(x, y)

    def scroll(self, x, y, dy):
        self.speed = max(0.4, min(2.5, self.speed * (1.12 ** dy)))
        self.say(f"Speed x{self.speed:.1f}")

    def splash(self, x, y, strength=0.6):
        best = min(self.cars, key=lambda c: math.hypot(c.x - x, c.y - y), default=None)
        if best:
            self._boost(best)

    def mash(self):
        for car in self.cars:
            self._boost(car)
        self.count("mashes")

    # ------------------------------------------------------------------ simulation
    def update(self, dt, people, now):
        self.now = now
        u = self.unit
        p = self.path
        L = p.length
        if not self.started:
            self.lights += dt
            if self.lights > 4.2:
                self.started = True
        obs = self._obstacles(people)
        acc, brake = 170 * u * self.speed, 420 * u * self.speed

        order = sorted(self.cars, key=lambda c: c.s)
        for car in self.cars:
            if not self.started:
                break
            car.blocked = False
            target = min(car.vmax, float(self.vlim[p.index(car.s)]) * car.skill) * self.speed
            if car.boost > 0:
                car.boost -= dt
                target *= 1.4
                if self.rng.random() < dt * 30:
                    bx, by = local(car.x, car.y, car.a, -self.car_l * 0.55, self.rng.uniform(-0.3, 0.3) * self.car_w)
                    a = car.a + math.pi + self.rng.uniform(-0.5, 0.5)
                    sp = self.rng.uniform(60, 140) * u
                    self.sparks.add(bx, by, math.cos(a) * sp, math.sin(a) * sp, 0.35, 3.2 * u, 0.5 * u,
                                    (255, 210, 90), (0, 0, 0), drag=2.0)
            # Follow the car ahead in this lane, or overtake if the other lane is clear
            other = self.lanes[1] if car.target_lane == self.lanes[0] else self.lanes[0]
            for o in order:
                if o is car:
                    continue
                gap = p.ahead(car.s, o.s)
                if gap < self.car_l * 4 and abs(o.lane - car.lane) < self.car_w * 1.1:
                    room = gap - self.car_l * 1.15
                    target = min(target, o.v + max(0.0, room) * 1.5)
                    if room < self.car_l * 1.5 and self._lane_clear(car, other, -self.car_l * 1.2, self.car_l * 3, obs):
                        car.target_lane = other
                        self.count("overtakes")
            # People on the track: steer round them, or stop
            for s_o, lat_o, r_o in obs:
                gap = p.ahead(car.s, s_o)
                if gap > 240 * u:
                    continue
                if abs(car.target_lane - lat_o) < r_o + self.car_w * 0.7:
                    # Merge into the other lane if the stretch right beside us is free
                    if abs(other - lat_o) >= r_o + self.car_w * 0.7 and \
                            self._lane_clear(car, other, -self.car_l * 1.2, min(gap, 110 * u) + self.car_l * 1.5, obs):
                        car.target_lane = other
                        self.count("dodges")
                    else:
                        stop = max(0.0, gap - r_o - self.car_l * 0.6 - 6 * u)
                        target = min(target, math.sqrt(2 * brake * stop))
                        car.blocked = True
            if car.spin > 0:
                car.spin -= dt
                car.spin_angle += dt * 12.0 * max(0.2, car.spin)
                target = 0.0
                if car.v > 40 * u:
                    self._skid(car)
            else:
                car.spin_angle *= max(0.0, 1.0 - dt * 6)
            dv = target - car.v
            if dv < -brake * dt * 3 and car.v > 160 * u and self.rng.random() < 0.5:
                self._skid(car)  # only really late braking leaves marks
            car.v += max(-brake * dt * (2.5 if car.spin > 0 else 1.0), min(acc * dt, dv))
            car.v = max(0.0, car.v)
            if car.blocked and car.v < 1 and not car.halted:
                self.count("stops_for_people")
            car.halted = car.blocked and car.v < 1
            step = 70 * u * dt
            car.lane += max(-step, min(step, car.target_lane - car.lane))
            s_old = car.s
            car.s = (car.s + car.v * dt) % L
            if car.s < s_old:
                car.laps += 1
                self.count("laps")

        for car in self.cars:
            car.x, car.y, car.a = p.offset(car.s, car.lane)
        self.sparks.update(dt)

        # Fade old skid marks a little every few seconds
        self.fade_marks += dt
        if self.fade_marks > 5:
            self.fade_marks = 0
            self.bg.set_alpha(40)
            self.marks.blit(self.bg, (0, 0))
            self.bg.set_alpha(None)

    def _lane_clear(self, car, lane, behind, ahead, obs):
        p = self.path
        for o in self.cars:
            if o is car:
                continue
            d = p.ahead(car.s, o.s)
            if d > p.length / 2:
                d -= p.length
            if behind < d < ahead and abs(o.lane - lane) < self.car_w * 1.2:
                return False
        for s_o, lat_o, r_o in obs:
            d = p.ahead(car.s, s_o)
            if d < ahead + r_o and abs(lane - lat_o) < r_o + self.car_w * 0.7:
                return False
        return True

    def _skid(self, car):
        for dy in (-self.car_w * 0.38, self.car_w * 0.38):
            x0, y0 = local(car.x, car.y, car.a + car.spin_angle, -self.car_l * 0.3, dy)
            x1, y1 = local(car.x, car.y, car.a + car.spin_angle, -self.car_l * 0.3 - 8 * self.unit, dy)
            pygame.draw.line(self.marks, (24, 24, 26), (x0, y0), (x1, y1), max(2, int(3 * self.unit)))

    # ------------------------------------------------------------------ drawing
    def _rotated(self, car, angle):
        key = int(round(math.degrees(angle) / 3.0)) % 120
        hit = car.cache.get(key)
        if hit is None:
            spr, sh = self.sprites[car.idx]
            deg = -key * 3.0
            hit = (pygame.transform.rotozoom(spr, deg, 1.0), pygame.transform.rotozoom(sh, deg, 1.0))
            car.cache[key] = hit
        return hit

    def draw(self, surf):
        from ..ui import text

        surf.blit(self.marks, (0, 0))
        u = self.unit
        for cx, cy, *_ in self.cones:   # orange cones with a white band
            r = 10 * u
            pygame.draw.circle(surf, (255, 255, 255), (cx, cy), r + lw(self, 1.2))
            pygame.draw.circle(surf, (255, 120, 20), (cx, cy), r)
            pygame.draw.circle(surf, (255, 255, 255), (cx, cy), r * 0.55)
            pygame.draw.circle(surf, (255, 120, 20), (cx, cy), r * 0.32)
        self.sparks.draw(surf)
        for car in self.cars:
            spr, sh = self._rotated(car, car.a + car.spin_angle)
            if not self.minimal:
                surf.blit(sh, sh.get_rect(center=(car.x + 3 * u, car.y + 4 * u)))
            surf.blit(spr, spr.get_rect(center=(car.x, car.y)))
        if not self.started:  # five red lights, then lights out and go
            x0, y0, a = self.path.offset(20 * u, -(self.hw + 34 * u))  # on the infield side of the line
            lit = min(5, int(self.lights / 0.7))
            pygame.draw.rect(surf, (12, 12, 12), pygame.Rect(0, 0, 100 * u, 26 * u).move(x0 - 50 * u, y0 - 13 * u),
                             border_radius=int(6 * u))
            for i in range(5):
                cx, cy = x0 + (i - 2) * 19 * u, y0
                pygame.draw.circle(surf, (40, 10, 10), (cx, cy), 8 * u)
                if i < lit and self.lights < 3.8:
                    pygame.draw.circle(surf, (255, 40, 30), (cx, cy), 8 * u)
        if self.show_board and self.started:
            ranked = sorted(self.cars, key=lambda c: (c.laps, c.s), reverse=True)
            cx, cy = self.w * 0.42, self.h * 0.5
            if ranked:
                k = 1.5 if self.outline else 1.0  # bigger on dark floors
                text(surf, f"LAP {ranked[0].laps + 1}", (cx, cy - 34 * u * k), int(30 * u * k), (245, 245, 245))
                for i, c in enumerate(ranked[:6]):
                    x = cx + (i - (min(6, len(ranked)) - 1) / 2) * 22 * u * k
                    if self.outline:
                        pygame.draw.rect(surf, (235, 235, 235), (x - 10 * u * k, cy - 10 * u * k, 20 * u * k, 20 * u * k),
                                         border_radius=4)
                    pygame.draw.rect(surf, c.color, (x - 8 * u * k, cy - 8 * u * k, 16 * u * k, 16 * u * k), border_radius=3)
                    text(surf, str(i + 1), (x, cy + 18 * u * k), int(18 * u * k), (220, 220, 220) if self.outline else (170, 170, 170))

    # ------------------------------------------------------------------ interface
    def self_motion_near(self, x, y):
        lim = (self.car_l * 0.9) ** 2
        return any((c.x - x) ** 2 + (c.y - y) ** 2 < lim for c in self.cars)

    def gauges(self):
        return {"cars_moving": sum(1 for c in self.cars if c.v > 20 * self.unit),
                "cars_blocked": sum(1 for c in self.cars if c.blocked), "cones": len(self.cones)}

    def state(self):
        return {"started": self.started,
                "cars": [{"s": round(c.s), "v": round(c.v), "laps": c.laps, "lane": round(c.lane),
                          "blocked": c.blocked} for c in self.cars]}
