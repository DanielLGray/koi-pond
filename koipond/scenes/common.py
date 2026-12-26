"""Shared pieces for scenes: the base class, spline paths and small drawing helpers."""
from __future__ import annotations

import math
import random

import numpy as np
import pygame
from pygame import gfxdraw

TAU = math.tau


def poly(surf, color, pts, aa=False):
    """Filled polygon; with aa, an antialiased outline smooths the jaggies."""
    pygame.draw.polygon(surf, color, pts)
    if aa:
        gfxdraw.aapolygon(surf, pts, color)  # pygame 2 takes float points


def disc(surf, color, center, r, aa=False):
    pygame.draw.circle(surf, color, center, r)
    if aa and r >= 2:
        gfxdraw.aacircle(surf, int(round(center[0])), int(round(center[1])), int(round(r)), color)


def mix(a, b, t):
    t = 0.0 if t < 0 else 1.0 if t > 1 else t
    return (int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t), int(a[2] + (b[2] - a[2]) * t))


def scale(c, k):
    return (min(255, int(c[0] * k)), min(255, int(c[1] * k)), min(255, int(c[2] * k)))


def lw(scene, px):
    """A line width of px (at 960x540), scaled for resolution and the floor's line_scale."""
    return max(1, int(round(px * scene.unit * scene.ls)))


class Scene:
    """What every scene provides. Coordinates are canvas pixels (960x540 by default)."""

    name = "scene"
    title = "Scene"

    def __init__(self, size, cfg, seed=None):
        self.w, self.h = size
        self.cfg = cfg
        self.rng = random.Random(seed)
        self.unit = min(self.w, self.h) / 540.0  # sizes are tuned for a 960x540 canvas
        self.calm_seconds = float(cfg["behaviour"]["calm_seconds"])
        dc = cfg["display"]
        self.aa = bool(dc.get("antialias", False))
        self.outline = bool(dc.get("outline", False))       # light rims round moving things
        self.ls = float(dc.get("line_scale", 1.0))          # line thickness multiplier
        self.minimal = dc.get("backdrop", "full") == "minimal"  # black surround, lit functional bands
        self.counters = {}
        self.now = 0.0
        self.audience = None   # "adult" / "kid" when the mode is forced (set by the app each frame)
        self.pointer = None    # (x, y) of the mouse while it's in use, else None
        self.toast = None      # (message, seconds) for the app to show, e.g. "Speed x1.3"
        self.ease = 1.0        # games: how much easier than standard for the children playing (play.py)

    def count(self, key, n=1):
        self.counters[key] = self.counters.get(key, 0) + n

    def update(self, dt, people, now):
        raise NotImplementedError

    def draw(self, surf):
        raise NotImplementedError

    def poke(self, x, y):
        """Do something fun at (x, y)."""

    # Mouse and keyboard. The defaults make every scene do *something*; scenes override them.
    def press(self, x, y, button):
        """Mouse button down: 1 left, 2 middle (a short click), 3 right."""
        self.poke(x, y)
        self.count("clicks")

    def release(self, x, y, button, vx, vy):
        """Mouse button up, with how fast the mouse was moving (px/s)."""

    def scroll(self, x, y, dy):
        """Mouse wheel: dy > 0 is away from you."""

    def splash(self, x, y, strength=0.6):
        """A key press: the keyboard is mapped onto the floor, so this lands where the key sits."""
        self.poke(x, y)

    def mash(self):
        """Lots of keys at once (at most every few seconds): something bigger."""
        for _ in range(3):
            self.poke(self.rng.uniform(0.15, 0.85) * self.w, self.rng.uniform(0.15, 0.85) * self.h)
        self.count("mashes")

    def hear(self, kind, value):
        """A sound from the room (hearing.py): "clap" or "shout" (strength 0..1), or "voice"
        ((pitch Hz, loudness 0..1)) while someone sings or hums. A clap or a shout is like mashing
        the keys (something bigger); what singing does is each scene's own (nothing, here)."""
        if kind in ("clap", "shout"):
            self.mash()

    def say(self, msg, seconds=1.5):
        self.toast = (msg, seconds)

    def self_motion_near(self, x, y):
        """True where the scene's own animation would look like motion to the camera."""
        return False

    def gauges(self):
        """Numbers worth averaging in the metrics log (e.g. how many cars are stopped)."""
        return {}

    def state(self):
        """A dump of the simulation for snapshots."""
        return {}


def pitch_place(hz, lo=150.0, hi=800.0):
    """A sung note's place, 0 (low) to 1 (high), on a musical (log) scale: a child's range."""
    if not hz or hz <= 0:
        return 0.5
    return min(1.0, max(0.0, math.log(hz / lo) / math.log(hi / lo)))


# ---------------------------------------------------------------------------- paths
def catmull_rom(pts, closed, n=24):
    P = [tuple(map(float, p)) for p in pts]
    ext = ([P[-1]] + P + [P[0], P[1]]) if closed else ([P[0]] + P + [P[-1]])
    out = []
    for i in range(1, len(ext) - 2):
        (x0, y0), (x1, y1), (x2, y2), (x3, y3) = ext[i - 1], ext[i], ext[i + 1], ext[i + 2]
        for k in range(n):
            t = k / n
            t2, t3 = t * t, t * t * t
            out.append((
                0.5 * (2 * x1 + (-x0 + x2) * t + (2 * x0 - 5 * x1 + 4 * x2 - x3) * t2 + (-x0 + 3 * x1 - 3 * x2 + x3) * t3),
                0.5 * (2 * y1 + (-y0 + y2) * t + (2 * y0 - 5 * y1 + 4 * y2 - y3) * t2 + (-y0 + 3 * y1 - 3 * y2 + y3) * t3),
            ))
    if not closed:
        out.append(P[-1])
    return out


class Path:
    """A smooth curve through control points, resampled every `step` pixels.

    s is the distance along the path. at(s) gives (x, y, heading). On an open path, s beyond
    the ends carries on in a straight line, so vehicles can drive on and off the screen."""

    def __init__(self, pts, closed=False, step=3.0):
        dense = np.array(catmull_rom(pts, closed))
        if closed:
            dense = np.vstack([dense, dense[:1]])
        seg = np.hypot(np.diff(dense[:, 0]), np.diff(dense[:, 1]))
        cum = np.concatenate([[0.0], np.cumsum(seg)])
        self.length = float(cum[-1])
        self.closed = closed
        n = max(2, int(self.length / step))
        self.step = self.length / n
        self.s = np.arange(n + (0 if closed else 1)) * self.step
        self.xs = np.interp(self.s, cum, dense[:, 0])
        self.ys = np.interp(self.s, cum, dense[:, 1])
        if closed:
            dx = np.roll(self.xs, -1) - np.roll(self.xs, 1)
            dy = np.roll(self.ys, -1) - np.roll(self.ys, 1)
        else:
            dx = np.gradient(self.xs)
            dy = np.gradient(self.ys)
        self.angle = np.arctan2(dy, dx)
        d = np.diff(np.unwrap(np.concatenate([self.angle, self.angle[:1]] if closed else [self.angle])))
        curv = np.abs(d) / self.step
        if not closed:
            curv = np.concatenate([curv, curv[-1:]])
        k = np.ones(9) / 9  # smooth
        self.curv = np.convolve(np.concatenate([curv[-4:], curv, curv[:4]]), k, mode="valid") if closed \
            else np.convolve(np.pad(curv, 4, mode="edge"), k, mode="valid")
        self.n = len(self.xs)

    def index(self, s):
        if self.closed:
            s %= self.length
        return int(min(self.n - 1, max(0, s / self.step)))

    def at(self, s):
        if self.closed:
            s %= self.length
        elif s < 0 or s > self.length:
            i = 0 if s < 0 else self.n - 1
            a = float(self.angle[i])
            ds = s if s < 0 else s - self.length
            return float(self.xs[i]) + math.cos(a) * ds, float(self.ys[i]) + math.sin(a) * ds, a
        f = s / self.step
        i = int(f)
        j = (i + 1) % self.n if self.closed else min(i + 1, self.n - 1)
        t = f - i
        i %= self.n
        a0, a1 = float(self.angle[i]), float(self.angle[j])
        da = (a1 - a0 + math.pi) % TAU - math.pi
        return (float(self.xs[i] + (self.xs[j] - self.xs[i]) * t),
                float(self.ys[i] + (self.ys[j] - self.ys[i]) * t), a0 + da * t)

    def offset(self, s, d):
        """Point d pixels to the left of the path (left as seen driving along +s)."""
        x, y, a = self.at(s)
        return x + math.sin(a) * d, y - math.cos(a) * d, a

    def nearest(self, x, y):
        """(s, signed lateral distance, distance) of the closest point on the path."""
        dx = self.xs - x
        dy = self.ys - y
        i = int(np.argmin(dx * dx + dy * dy))
        a = float(self.angle[i])
        lat = -(float(dx[i]) * math.sin(a) - float(dy[i]) * math.cos(a))
        return float(self.s[i]), lat, math.hypot(float(dx[i]), float(dy[i]))

    def ahead(self, s_from, s_to, direction=1):
        """Distance from s_from forward (in `direction`) to s_to."""
        d = (s_to - s_from) * direction
        if self.closed:
            d %= self.length
        return d

    def polyline(self, d=0.0, every=1):
        if d == 0.0:
            return list(zip(self.xs[::every].tolist(), self.ys[::every].tolist()))
        sx = self.xs + np.sin(self.angle) * d
        sy = self.ys - np.cos(self.angle) * d
        return list(zip(sx[::every].tolist(), sy[::every].tolist()))


# ---------------------------------------------------------------------------- drawing helpers
def rect_poly(cx, cy, length, width, angle, dx=0.0, dy=0.0):
    """Corners of a length x width rectangle centred at (cx, cy) + (dx, dy) in its own frame."""
    c, s = math.cos(angle), math.sin(angle)
    ox, oy = cx + dx * c - dy * s, cy + dx * s + dy * c
    hl, hw = length / 2, width / 2
    return [(ox + hl * c - hw * s, oy + hl * s + hw * c), (ox - hl * c - hw * s, oy - hl * s + hw * c),
            (ox - hl * c + hw * s, oy - hl * s - hw * c), (ox + hl * c + hw * s, oy + hl * s - hw * c)]


def local(cx, cy, angle, dx, dy):
    c, s = math.cos(angle), math.sin(angle)
    return cx + dx * c - dy * s, cy + dx * s + dy * c


def edge_fade(img, frac=0.06):
    """Darken an (h, w, 3) float image toward its border so the projection has no hard edge."""
    h, w = img.shape[:2]
    e = frac * min(w, h)
    xs = np.minimum(np.arange(w), np.arange(w)[::-1]).astype(np.float32)
    ys = np.minimum(np.arange(h), np.arange(h)[::-1]).astype(np.float32)
    f = np.clip(np.minimum(ys[:, None], xs[None, :]) / e, 0, 1)
    f = f * f * (3 - 2 * f)
    img *= f[..., None]
    return img


def to_surface(img):
    arr = np.clip(img, 0, 255).astype(np.uint8).transpose(1, 0, 2)
    surf = pygame.Surface((arr.shape[0], arr.shape[1]))
    pygame.surfarray.blit_array(surf, np.ascontiguousarray(arr))
    return surf


def noise(w, h, cells, nprng):
    from ..pond import _smooth_noise

    return _smooth_noise(w, h, cells, nprng)


class Particles:
    """Cheap fading dots (droplets, sparks, smoke). Colour fades toward the background colour."""

    def __init__(self):
        self.items = []

    def add(self, x, y, vx, vy, life, r0, r1, color, bg, drag=0.0):
        self.items.append([x, y, vx, vy, 0.0, life, r0, r1, color, bg, drag])

    def update(self, dt):
        keep = []
        for p in self.items:
            p[4] += dt
            if p[4] < p[5]:
                p[0] += p[2] * dt
                p[1] += p[3] * dt
                if p[10]:
                    k = max(0.0, 1.0 - p[10] * dt)
                    p[2] *= k
                    p[3] *= k
                keep.append(p)
        self.items = keep

    def draw(self, surf, strength=1.0):
        for x, y, _, _, age, life, r0, r1, color, bg, _ in self.items:
            t = age / life
            r = r0 + (r1 - r0) * t
            if r >= 0.5:
                pygame.draw.circle(surf, mix(bg, color, (1.0 - t) * strength), (x, y), r)

    def __len__(self):
        return len(self.items)
