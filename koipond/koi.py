"""Procedural koi: swimming behaviour and top-down drawing.

Each fish is a chain of spine points that follows its head (so it bends
naturally when it turns), with a travelling sine wave added at draw time for
the tail beat. Everything is plain pygame.draw calls so it runs on a Pi 3A+.
"""
from __future__ import annotations

import math

import pygame

from .scenes.common import poly

TAU = math.tau
# Half-width of the body at each spine point, nose -> tail peduncle.
PROFILE = (0.60, 0.84, 0.97, 1.0, 0.97, 0.90, 0.80, 0.68, 0.56, 0.44, 0.34, 0.26)
N = len(PROFILE)
MAX_BEND = 0.19  # radians each spine joint may bend relative to the previous one

WHITE = (244, 240, 230)
BLACK = (28, 28, 30)

VARIETIES = {
    # name: weight
    "kohaku": 3.0,
    "sanke": 2.0,
    "showa": 2.0,
    "tancho": 1.0,
    "ogon": 1.5,
    "orenji": 1.5,
    "chagoi": 1.0,
    "asagi": 1.0,
    "platinum": 1.0,
}


def mix(a, b, t):
    return (
        int(a[0] + (b[0] - a[0]) * t),
        int(a[1] + (b[1] - a[1]) * t),
        int(a[2] + (b[2] - a[2]) * t),
    )


def wrap(a):
    return (a + math.pi) % TAU - math.pi


def brighten(c, b):
    """Scale a colour by b. Above 1.0 it also tints toward white, so whites stay white."""
    if b == 1.0:
        return c
    s = (min(255, int(c[0] * b)), min(255, int(c[1] * b)), min(255, int(c[2] * b)))
    return mix(s, (255, 255, 255), (b - 1.0) * 0.3) if b > 1.0 else s


def _red(rng):
    return (rng.randint(208, 236), rng.randint(42, 82), rng.randint(18, 40))


def _blobs(rng, clusters, color, t_range=(0.05, 0.85), r_range=(0.45, 0.9), circles=(2, 4)):
    """Irregular patches made from overlapping circles kept inside the body."""
    out = []
    for _ in range(clusters):
        centre = rng.uniform(*t_range)
        side = rng.uniform(-0.3, 0.3)
        for _ in range(rng.randint(*circles)):
            r = rng.uniform(*r_range)
            lim = max(0.0, 0.95 - r)
            o = max(-lim, min(lim, side + rng.uniform(-0.3, 0.3)))
            t = min(0.95, max(0.0, centre + rng.uniform(-0.07, 0.07)))
            out.append((t, o, r, color))
    return out


def make_pattern(variety, rng):
    """Return (base colour, [(t, offset, radius, colour)], ridge colour)."""
    if variety == "kohaku":
        base, patches = WHITE, _blobs(rng, rng.randint(2, 4), _red(rng))
    elif variety == "sanke":
        base = WHITE
        patches = _blobs(rng, rng.randint(2, 3), _red(rng))
        patches += _blobs(rng, rng.randint(3, 6), BLACK, (0.2, 0.9), (0.18, 0.32), (1, 2))
    elif variety == "showa":
        base = BLACK
        patches = _blobs(rng, rng.randint(2, 3), _red(rng))
        patches += _blobs(rng, 2, WHITE, (0.1, 0.8), (0.3, 0.6), (1, 3))
    elif variety == "tancho":
        base, patches = WHITE, [(0.07, 0.0, 0.62, _red(rng))]
    elif variety == "ogon":
        base, patches = (240, rng.randint(178, 200), 58), []
    elif variety == "orenji":
        base, patches = (246, rng.randint(120, 150), 36), []
    elif variety == "chagoi":
        base, patches = (rng.randint(150, 172), 108, 68), []
    elif variety == "asagi":
        base = (112, 138, 168)
        orange = (236, 112, 44)
        patches = [(0.04, s * 0.55, 0.38, orange) for s in (-1, 1)]
        patches += [(t, s * 0.72, 0.24, orange) for t in (0.35, 0.5, 0.65, 0.8) for s in (-1, 1)]
    else:  # platinum
        base, patches = (228, 230, 234), []
    if variety in ("ogon", "platinum", "orenji"):
        ridge = mix(base, (255, 255, 255), 0.45)  # metallic sheen
    else:
        ridge = mix(base, (0, 0, 0), 0.12)
    return base, patches, ridge


def pick_variety(rng):
    names = list(VARIETIES)
    return rng.choices(names, weights=[VARIETIES[n] for n in names])[0]


class Koi:
    def __init__(self, x, y, length, rng, variety=None):
        self.rng = rng
        self.base_length = length
        self.scale = 1.0          # grows toward scale_target (bigger koi come to grown-ups)
        self.scale_target = 1.0
        self.length = length
        self.seg = length * 0.74 / (N - 1)
        self.half_w = length * 0.10
        self.fin_mult = rng.choice((1.0, 1.0, 1.0, 1.35, 1.6))  # a few long-finned "butterfly" koi
        self.tail_len = length * 0.22 * math.sqrt(self.fin_mult)
        self.heading = rng.uniform(0, TAU)
        self.x, self.y = x, y
        c, s = math.cos(self.heading), math.sin(self.heading)
        self.xs = [x - c * i * self.seg for i in range(N)]
        self.ys = [y - s * i * self.seg for i in range(N)]
        self.cruise = length * rng.uniform(0.30, 0.48)  # px/s
        self.base_cruise = self.cruise
        self.speed = self.cruise
        self.turn = 0.0
        self.phase = rng.uniform(0, TAU)
        self.fear = 0.0
        self.flee_x = self.flee_y = 0.0
        self.boldness = rng.random()
        self.orbit = rng.random()     # how far out this fish circles a visitor (makes a loose crowd)
        self.approaching = False
        self.depth = rng.uniform(0.05, 0.5)
        self.depth_target = self.depth
        self.depth_timer = rng.uniform(3, 10)
        self.gulp_timer = rng.uniform(6, 25)
        self.feeding = False
        self.variety = variety or pick_variety(rng)
        self.base, self.patches, self.ridge = make_pattern(self.variety, rng)
        self.brightness = 1.0
        self.rim = 0.0          # >0: a light outline this many pixels wide (for dark floors)
        self._col_key = None
        self._geom = None

    def set_scale(self, s):
        """Resize the fish (smoothly, a little each frame: the spine follows at the new spacing)."""
        self.scale = s
        L = self.base_length * s
        self.length = L
        self.seg = L * 0.74 / (N - 1)
        self.half_w = L * 0.10
        self.tail_len = L * 0.22 * math.sqrt(self.fin_mult)
        self.cruise = self.base_cruise * s

    # ------------------------------------------------------------------ behaviour
    def scare(self, sx, sy, amount):
        dx, dy = self.x - sx, self.y - sy
        d = math.hypot(dx, dy) or 1.0
        self.flee_x += dx / d * amount
        self.flee_y += dy / d * amount
        self.fear = min(1.0, max(self.fear, amount))
        self.depth_target = 0.75  # dive when startled

    def update(self, dt, pond):
        rng = self.rng
        W, H = pond.w, pond.h
        h = self.heading
        fx, fy = math.cos(h), math.sin(h)
        dx, dy = fx, fy

        # Soft walls
        m = pond.margin + self.length * 0.4
        if self.x < m:
            dx += 2.5 * (m - self.x) / m
        elif self.x > W - m:
            dx -= 2.5 * (self.x - (W - m)) / m
        if self.y < m:
            dy += 2.5 * (m - self.y) / m
        elif self.y > H - m:
            dy -= 2.5 * (self.y - (H - m)) / m

        # Separation + loose cohesion
        sep = self.length * 0.9
        cx = cy = 0.0
        n = 0
        for o in pond.fish:
            if o is self:
                continue
            ox, oy = self.x - o.x, self.y - o.y
            d2 = ox * ox + oy * oy
            if d2 < sep * sep and d2 > 1e-6:
                d = math.sqrt(d2)
                w = (1.0 - d / sep) * 1.5
                dx += ox / d * w
                dy += oy / d * w
            cx += o.x
            cy += o.y
            n += 1
        if n and self.fear < 0.2:
            cx, cy = cx / n - self.x, cy / n - self.y
            d = math.hypot(cx, cy) or 1.0
            dx += cx / d * 0.12
            dy += cy / d * 0.12

        # Threats: moving people, splashes
        for tx, ty, radius, strength in pond.threats:
            ox, oy = self.x - tx, self.y - ty
            d = math.hypot(ox, oy)
            if d < radius:
                w = (1.0 - d / radius) * strength
                d = d or 1.0
                dx += ox / d * w * 4.0
                dy += oy / d * w * 4.0
                if w > self.fear:
                    self.fear = min(1.0, w)
                    self.depth_target = 0.7

        # Curiosity: someone standing still is "feeding time". Each calm spot has a level that
        # rises the longer they stay still; the boldest koi come first, then the rest.
        self.feeding = False
        self.approaching = False
        if self.fear < 0.25:
            best = None
            shy = 1.0 - self.boldness
            for px, py, ring, level, *_ in pond.calm_spots:
                if shy < level:
                    d = math.hypot(px - self.x, py - self.y)
                    if d < pond.attract_range and (best is None or d < best[0]):
                        best = (d, px, py, ring)
            if best:
                d, px, py, ring = best
                ring += self.orbit * self.length * 0.45  # loose crowd, not a single circle
                rx, ry = (self.x - px) / (d or 1.0), (self.y - py) / (d or 1.0)
                if d > ring * 2.0:
                    # Far away: swim straight over, a little eager
                    dx -= rx * 2.5
                    dy -= ry * 2.5
                    self.approaching = True
                else:
                    side = 1.0 if (fx * -ry + fy * rx) >= 0 else -1.0  # keep circling the same way
                    tx, ty = -ry * side, rx * side
                    pull = max(-1.0, min(1.5, (d - ring) / ring))
                    dx += tx * 1.2 - rx * pull * 2.0
                    dy += ty * 1.2 - ry * pull * 2.0
                    self.feeding = d < ring * 1.5
                self.depth_target = 0.0

        # Whirlpools (the mouse wheel): swim round with the current
        for sx, sy, s, rad in pond.swirls:
            ox, oy = self.x - sx, self.y - sy
            d = math.hypot(ox, oy)
            if 1.0 < d < rad:
                w = (1.0 - d / rad) * s
                dx += -oy / d * w * 2.2 - ox / d * abs(w) * 0.5
                dy += ox / d * w * 2.2 - oy / d * abs(w) * 0.5

        # Lingering flee impulse
        dx += self.flee_x * 3.0
        dy += self.flee_y * 3.0
        decay = max(0.0, 1.0 - dt * 1.5)
        self.flee_x *= decay
        self.flee_y *= decay

        # Wander
        self.turn += rng.gauss(0.0, 1.0) * dt * 2.2
        self.turn *= max(0.0, 1.0 - dt * 0.8)
        self.turn = max(-0.9, min(0.9, self.turn))

        want = math.atan2(dy, dx)
        diff = wrap(want - h)
        max_turn = (1.5 + 3.0 * self.fear) * dt
        h += max(-max_turn, min(max_turn, diff)) + self.turn * dt * (1.0 - self.fear)
        h = wrap(h)  # keep it bounded on installs that run for weeks
        self.heading = h

        target = self.cruise * (1.0 + 2.8 * self.fear) * (0.6 if self.feeding else 1.3 if self.approaching else 1.0)
        k = 3.0 if target > self.speed else 0.8
        self.speed += (target - self.speed) * min(1.0, dt * k)
        self.x += math.cos(h) * self.speed * dt
        self.y += math.sin(h) * self.speed * dt
        lo_x, hi_x = -0.03 * W, 1.03 * W
        lo_y, hi_y = -0.03 * H, 1.03 * H
        self.x = min(hi_x, max(lo_x, self.x))
        self.y = min(hi_y, max(lo_y, self.y))

        self.fear = max(0.0, self.fear - dt * 0.35)
        # Wrap at 4*pi: the fins use phase/2, so this keeps every wave continuous.
        self.phase = (self.phase + dt * (3.0 + 7.0 * self.speed / self.length)) % (2 * TAU)

        # Depth wanders; fish surface when calm, dive when scared
        self.depth_timer -= dt
        if self.depth_timer <= 0 and self.fear < 0.1 and not self.feeding:
            self.depth_target = rng.uniform(0.0, 0.55)
            self.depth_timer = rng.uniform(4, 12)
        self.depth += (self.depth_target - self.depth) * min(1.0, dt * 0.6)

        # Occasional surface gulp
        self.gulp_timer -= dt
        if self.gulp_timer <= 0:
            self.gulp_timer = rng.uniform(2, 5) if self.feeding else rng.uniform(8, 28)
            if self.depth < 0.25 and self.fear < 0.1:
                hx = self.x + math.cos(h) * self.length * 0.05
                hy = self.y + math.sin(h) * self.length * 0.05
                pond.add_ripple(hx, hy, 0.3, scare=False)

        if abs(self.scale_target - self.scale) > 0.003:
            self.set_scale(self.scale + (self.scale_target - self.scale) * min(1.0, dt * 0.7))

        self._follow()

    def _follow(self):
        xs, ys, seg = self.xs, self.ys, self.seg
        xs[0], ys[0] = self.x, self.y
        prev = self.heading + math.pi
        px, py = self.x, self.y
        for i in range(1, N):
            ang = math.atan2(ys[i] - py, xs[i] - px)
            d = wrap(ang - prev)
            if d > MAX_BEND:
                ang = prev + MAX_BEND
            elif d < -MAX_BEND:
                ang = prev - MAX_BEND
            px += math.cos(ang) * seg
            py += math.sin(ang) * seg
            xs[i], ys[i] = px, py
            prev = ang

    # ------------------------------------------------------------------ drawing
    def prepare(self):
        """Build the polygons for this frame (shared by the shadow and body passes)."""
        xs, ys = self.xs, self.ys
        L = self.length
        amp = L * 0.04 * min(1.6, 0.45 + 0.75 * self.speed / self.cruise)
        ph = self.phase
        qx, qy, nx, ny, w = [0.0] * N, [0.0] * N, [0.0] * N, [0.0] * N, [0.0] * N
        for i in range(N):
            a = i - 1 if i > 0 else 0
            b = i + 1 if i < N - 1 else N - 1
            tx, ty = xs[a] - xs[b], ys[a] - ys[b]
            d = math.hypot(tx, ty) or 1.0
            nxi, nyi = -ty / d, tx / d
            k = i / (N - 1)
            off = amp * k * math.sqrt(k) * math.sin(ph - i * 0.62)
            qx[i] = xs[i] + nxi * off
            qy[i] = ys[i] + nyi * off
            nx[i], ny[i] = nxi, nyi
            w[i] = self.half_w * PROFILE[i]

        left = [(qx[i] + nx[i] * w[i], qy[i] + ny[i] * w[i]) for i in range(N)]
        right = [(qx[i] - nx[i] * w[i], qy[i] - ny[i] * w[i]) for i in range(N)]
        f0x, f0y = ny[0], -nx[0]  # forward unit vector at the head
        cap = []
        for deg in (60, 30, 0, -30, -60):
            r = math.radians(deg)
            s = w[0] * (1.18 if deg == 0 else 1.05)
            cap.append((qx[0] + (f0x * math.cos(r) + nx[0] * math.sin(r)) * s,
                        qy[0] + (f0y * math.cos(r) + ny[0] * math.sin(r)) * s))
        body = left[::-1] + cap + right
        outer = None
        if self.rim > 0:  # the same outline, pushed out by the rim width
            e = self.rim
            lo = [(qx[i] + nx[i] * (w[i] + e), qy[i] + ny[i] * (w[i] + e)) for i in range(N)]
            ro = [(qx[i] - nx[i] * (w[i] + e), qy[i] - ny[i] * (w[i] + e)) for i in range(N)]
            co = []
            for deg in (60, 30, 0, -30, -60):
                r = math.radians(deg)
                s = w[0] * (1.18 if deg == 0 else 1.05) + e
                co.append((qx[0] + (f0x * math.cos(r) + nx[0] * math.sin(r)) * s,
                           qy[0] + (f0y * math.cos(r) + ny[0] * math.sin(r)) * s))
            outer = lo[::-1] + co + ro

        # Tail fin
        e = N - 1
        bx, by = -ny[e], nx[e]  # backward unit vector at the tail
        swish = math.sin(ph - N * 0.62) * 0.45
        cs, sn = math.cos(swish), math.sin(swish)
        bx, by = bx * cs - by * sn, bx * sn + by * cs
        tl = self.tail_len

        def ray(angle, length):
            c, s = math.cos(angle), math.sin(angle)
            return (qx[e] + (bx * c - by * s) * length, qy[e] + (bx * s + by * c) * length)

        tail = [
            (qx[e] + nx[e] * w[e] * 0.9, qy[e] + ny[e] * w[e] * 0.9),
            ray(0.45, tl * 0.55), ray(0.55, tl), ray(0.15, tl * 0.62),
            ray(-0.15, tl * 0.62), ray(-0.55, tl), ray(-0.45, tl * 0.55),
            (qx[e] - nx[e] * w[e] * 0.9, qy[e] - ny[e] * w[e] * 0.9),
        ]

        # Pectoral fins
        fins = []
        flap = 0.95 + 0.25 * math.sin(ph * 0.5)
        fl = L * 0.15 * self.fin_mult
        fwx, fwy = ny[2], -nx[2]
        for side in (1.0, -1.0):
            sx, sy = nx[2] * side, ny[2] * side
            base_x = qx[2] + sx * w[2] * 0.85
            base_y = qy[2] + sy * w[2] * 0.85
            c, s = math.cos(flap), math.sin(flap)
            dx, dy = sx * c - fwx * s, sy * c - fwy * s  # outwards, swept back
            fins.append([
                (base_x + fwx * w[2] * 0.15, base_y + fwy * w[2] * 0.15),
                (base_x + (dx + fwx * 0.35) * fl * 0.7, base_y + (dy + fwy * 0.35) * fl * 0.7),
                (base_x + dx * fl, base_y + dy * fl),
                (base_x + (dx - fwx * 0.6) * fl * 0.8, base_y + (dy - fwy * 0.6) * fl * 0.8),
                (base_x - fwx * w[2] * 0.45, base_y - fwy * w[2] * 0.45),
            ])

        self._geom = (qx, qy, nx, ny, w, body, tail, fins, f0x, f0y)
        self._outer = outer

    def _colors(self, water):
        key = (round(self.depth * 20), water, self.brightness)
        if key != self._col_key:
            b = self.brightness
            body = brighten(self.base, b)
            dim = self.depth * 0.28  # deeper fish fade a little toward the water colour
            base = mix(body, water, dim)
            self._cols = (
                base,
                mix(body, water, 0.30 + dim * 0.5),  # translucent fins
                mix(brighten(self.ridge, b), water, dim),
                [mix(brighten(c, b), water, dim) for (_, _, _, c) in self.patches],
                mix((18, 18, 20), base, 0.25),
                mix(body, (255, 255, 255), 0.65),  # rim: always light, even round a black koi
            )
            self._col_key = key
        return self._cols

    def draw_shadow(self, surf, color):
        _, _, _, _, _, body, tail, _, _, _ = self._geom
        off = 3.0 + self.length * 0.09 * (1.0 - self.depth)
        pygame.draw.polygon(surf, color, [(x + off, y + off * 1.2) for x, y in body])
        pygame.draw.polygon(surf, color, [(x + off, y + off * 1.2) for x, y in tail])

    def draw(self, surf, water, aa=False):
        qx, qy, nx, ny, w, body, tail, fins, f0x, f0y = self._geom
        base, fin, ridge, patch_cols, eye, rim = self._colors(water)
        poly(surf, fin, tail, aa)
        for f in fins:
            poly(surf, fin, f, aa)
        if self._outer is not None:
            pygame.draw.aalines(surf, rim, True, tail)
            for f in fins:
                pygame.draw.aalines(surf, rim, True, f)
            poly(surf, rim, self._outer, aa)
        poly(surf, base, body, aa)
        for (t, o, r, _), col in zip(self.patches, patch_cols):
            j = t * (N - 1)
            i0 = int(j)
            i1 = min(i0 + 1, N - 1)
            fr = j - i0
            px = qx[i0] + (qx[i1] - qx[i0]) * fr
            py = qy[i0] + (qy[i1] - qy[i0]) * fr
            wi = w[i0] + (w[i1] - w[i0]) * fr
            pygame.draw.circle(surf, col, (px + nx[i0] * o * wi, py + ny[i0] * o * wi), r * wi)
        lw = max(1, int(self.length / 90))
        pygame.draw.lines(surf, ridge, False, [(qx[i], qy[i]) for i in range(2, 9)], lw)
        er = max(1.2, self.length * 0.014)
        for side in (1.0, -1.0):
            pygame.draw.circle(
                surf, eye,
                (qx[0] + f0x * w[0] * 0.35 + nx[0] * w[0] * 0.72 * side,
                 qy[0] + f0y * w[0] * 0.35 + ny[0] * w[0] * 0.72 * side),
                er,
            )

    def body_point(self):
        """Mid-body point (used to ignore the camera seeing our own fish)."""
        return self.xs[N // 2], self.ys[N // 2]
