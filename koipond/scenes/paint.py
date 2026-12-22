"""Paint trails: walk and you leave colourful footprints; stand still and a puddle of paint blooms.

Everyone gets their own colour (a ring under their feet shows which). Footprints follow the way you
walk, left, right, left. The paint fades slowly, over a minute or two, so the floor never fills up.
With a mouse, hold the button and draw; the wheel changes the colour. Keys splat paint where they
sit on the floor.
"""
from __future__ import annotations

import math

import pygame

from .common import TAU, Scene, lw
from .toys import Sounds, speed, still_for, walkers

PALETTE = [(255, 80, 80), (255, 200, 40), (80, 160, 255), (90, 230, 110), (230, 110, 255), (255, 140, 40),
           (60, 230, 230), (255, 120, 190)]
STRIDE = 55.0         # px at 960x540 between footprints
FADE_EVERY = 0.5      # seconds


def _footprint(u, left):
    """A white footprint pointing up (toes at the top); left or right foot."""
    w, h = int(34 * u), int(70 * u)
    s = pygame.Surface((w, h), pygame.SRCALPHA)
    white = (255, 255, 255, 255)
    pygame.draw.ellipse(s, white, (w * 0.12, h * 0.22, w * 0.76, h * 0.5))      # ball of the foot
    pygame.draw.ellipse(s, white, (w * 0.2, h * 0.58, w * 0.6, h * 0.4))        # heel
    for k, (fx, fy, fr) in enumerate(((0.3, 0.13, 0.17), (0.52, 0.08, 0.12), (0.68, 0.1, 0.1),
                                       (0.8, 0.15, 0.085), (0.88, 0.23, 0.075))):
        pygame.draw.circle(s, white, (w * fx, h * fy), w * fr)
    return s if left else pygame.transform.flip(s, True, False)


def _splat(rng, r):
    """A paint splat: a blob, some lumps and a few drops."""
    size = int(r * 3.2)
    c = size / 2
    s = pygame.Surface((size, size), pygame.SRCALPHA)
    white = (255, 255, 255, 255)
    pygame.draw.circle(s, white, (c, c), r * 0.8)
    for _ in range(9):
        a = rng.uniform(0, TAU)
        d = rng.uniform(0.5, 0.9) * r
        pygame.draw.circle(s, white, (c + math.cos(a) * d, c + math.sin(a) * d), rng.uniform(0.25, 0.45) * r)
    for _ in range(7):
        a = rng.uniform(0, TAU)
        d = rng.uniform(1.05, 1.5) * r
        pygame.draw.circle(s, white, (c + math.cos(a) * d, c + math.sin(a) * d), rng.uniform(0.06, 0.14) * r)
    return s


def _tint(sprite, color):
    s = sprite.copy()
    s.fill(color + (255,), special_flags=pygame.BLEND_RGBA_MULT)
    return s


class Paint(Scene):
    name = "paint"
    title = "Paint trails"

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        u = self.unit
        self.canvas = pygame.Surface(size)
        self.canvas.fill((0, 0, 0))
        self.fade_mul = pygame.Surface(size)
        # (each half second: x252/256, then -1. Fresh paint halves in about 25 s and is gone in about a
        # minute and a quarter. The -1 finishes the dim tail, which a multiply alone never would.)
        self.fade_mul.fill((252, 252, 252))
        self.fade_sub = pygame.Surface(size)
        self.fade_sub.fill((1, 1, 1))
        self.next_fade = 0.0
        self.foot_imgs = {c: (_tint(_footprint(u, True), c), _tint(_footprint(u, False), c)) for c in PALETTE}
        self.splats = [_splat(self.rng, 40 * u) for _ in range(4)]
        self.who = {}            # pid -> [colour index, last print x, y, next foot is left, splatted]
        self.next_color = 0
        self.brush = 0           # the mouse's colour
        self.drawing = None      # last (x, y) while the button is held
        self.sounds = Sounds()
        self.counters = {"prints": 0, "splats": 0, "strokes": 0}

    # ------------------------------------------------------------------ painting
    def _color_for(self, p):
        w = self.who.get(p.pid)
        if w is None:
            w = self.who[p.pid] = [self.next_color % len(PALETTE), p.x, p.y, True, False]
            self.next_color += 1
        return w

    def _print(self, x, y, angle, color, left):
        spr = self.foot_imgs[color][0 if left else 1]
        # The sprite points up; turn it to face the way they're walking
        deg = math.degrees(math.atan2(-math.cos(angle), -math.sin(angle)))
        img = pygame.transform.rotate(spr, deg)
        side = -1 if left else 1
        ox, oy = math.sin(angle) * 14 * self.unit * side, -math.cos(angle) * 14 * self.unit * side
        self.canvas.blit(img, img.get_rect(center=(int(x - ox), int(y - oy))))
        self.count("prints")

    def _splat_at(self, x, y, color, scale=1.0):
        spr = self.splats[self.rng.randrange(len(self.splats))]
        if scale != 1.0:
            spr = pygame.transform.smoothscale(spr, (max(2, int(spr.get_width() * scale)),) * 2)
        spr = pygame.transform.rotate(_tint(spr, color), self.rng.uniform(0, 360))
        self.canvas.blit(spr, spr.get_rect(center=(int(x), int(y))))
        self.sounds.play("splat", 0.8, gap=0.08)
        self.count("splats")

    # ------------------------------------------------------------------ input
    def poke(self, x, y):
        self._splat_at(x, y, PALETTE[self.rng.randrange(len(PALETTE))], 0.8)

    def press(self, x, y, button):
        if button != 1:    # short wheel clicks arrive as a single press on release
            self._splat_at(x, y, PALETTE[self.brush], 1.4)
        else:
            self.drawing = (x, y)
            pygame.draw.circle(self.canvas, PALETTE[self.brush], (x, y), lw(self, 7))
            self.count("strokes")

    def release(self, x, y, button, vx, vy):
        if button == 1:
            self.drawing = None

    def scroll(self, x, y, dy):
        self.brush = (self.brush + (1 if dy > 0 else -1)) % len(PALETTE)

    def splash(self, x, y, strength=0.6):
        self._splat_at(x, y, PALETTE[self.rng.randrange(len(PALETTE))], 0.6 + 0.5 * strength)

    def mash(self):
        cx, cy = self.rng.uniform(0.25, 0.75) * self.w, self.rng.uniform(0.25, 0.75) * self.h
        for k, c in enumerate(PALETTE):
            a = k * TAU / len(PALETTE)
            self._splat_at(cx + math.cos(a) * 110 * self.unit, cy + math.sin(a) * 110 * self.unit, c, 0.9)
        self.count("mashes")

    # ------------------------------------------------------------------ simulation
    def update(self, dt, people, now):
        self.now = now
        u = self.unit
        if now >= self.next_fade:      # the paint fades slowly (multiply, then the last few levels)
            self.next_fade = now + FADE_EVERY
            self.canvas.blit(self.fade_mul, (0, 0), special_flags=pygame.BLEND_RGB_MULT)
            self.canvas.blit(self.fade_sub, (0, 0), special_flags=pygame.BLEND_RGB_SUB)
        here = set()
        feet = walkers(self, people)
        for p in feet:
            here.add(p.pid)
            w = self._color_for(p)
            color = PALETTE[w[0]]
            d = math.hypot(p.x - w[1], p.y - w[2])
            if d >= STRIDE * u:
                angle = math.atan2(p.y - w[2], p.x - w[1])
                self._print(p.x, p.y, angle, color, w[3])
                w[1], w[2], w[3] = p.x, p.y, not w[3]
                w[4] = False
            elif not w[4] and still_for(p, now) > 1.5 and speed(p) < 40 * u:
                self._splat_at(p.x, p.y, color, 0.9 + min(0.6, p.r / (120 * u)))   # a puddle blooms
                w[4] = True
        for pid in [k for k in self.who if k not in here]:
            del self.who[pid]
        if self.drawing is not None:
            if self.pointer is None:
                self.drawing = None
            else:
                x0, y0 = self.drawing
                x1, y1 = self.pointer
                width = lw(self, 7)
                pygame.draw.line(self.canvas, PALETTE[self.brush], (x0, y0), (x1, y1), width * 2)
                pygame.draw.circle(self.canvas, PALETTE[self.brush], (x1, y1), width)
                self.drawing = (x1, y1)
        self.people_now = [(p.x, p.y, p.r, PALETTE[self.who[p.pid][0]]) for p in feet]

    # ------------------------------------------------------------------ drawing
    def draw(self, surf):
        surf.blit(self.canvas, (0, 0))
        for x, y, r, c in getattr(self, "people_now", []):      # whose colour is whose
            pygame.draw.circle(surf, c, (x, y), max(20 * self.unit, r * 0.9), lw(self, 2))
        if self.pointer is not None:
            pygame.draw.circle(surf, PALETTE[self.brush], self.pointer, lw(self, 7), lw(self, 2))

    # ------------------------------------------------------------------ interface
    def gauges(self):
        return {"painters": len(self.who)}

    def state(self):
        return {"painters": {str(k): v[0] for k, v in self.who.items()}}
