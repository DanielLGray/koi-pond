"""Shared bits for the toddler scenes (bubble wrap, follow-me bubbles, colour pop, fireflies, paint,
lava, moles): who's standing still, stars, soft glows, and paced sound effects.

Toddler rules for all of them: big targets, nothing to read, nothing to lose, and something happens
straight away whatever you do.
"""
from __future__ import annotations

import math
import time

import pygame

from .. import sound
from ..camera import BODY
from ..people import POINTER


def speed(p):
    return math.hypot(p.vx, p.vy)


def still_for(p, now):
    """How long this person has been standing (nearly) still, in seconds."""
    return max(0.0, now - p.still_since)


def walkers(scene, people, *, include_pointer=False):
    """Only players inside the projection. The mouse can attract lights without stepping on them."""
    return [p for p in people if (p.cls in BODY or (include_pointer and p.cls == POINTER))
            and 0 <= p.x < scene.w and 0 <= p.y < scene.h]


def star(cx, cy, r, inner=0.45, rot=-math.pi / 2, n=5):
    """The points of an n-pointed star."""
    return [(cx + math.cos(rot + i * math.pi / n) * (r if i % 2 == 0 else r * inner),
             cy + math.sin(rot + i * math.pi / n) * (r if i % 2 == 0 else r * inner)) for i in range(2 * n)]


def glow(radius, color, levels=1):
    """A soft round light on black, for BLEND_ADD blits: a bright core fading to nothing.
    levels > 1: a list of that many, from faint to full brightness (pick one per frame: no scaling)."""
    radius = max(2.0, float(radius))
    size = int(radius * 2) + 2
    c = size / 2
    out = []
    for lv in range(1, levels + 1):
        k = lv / levels
        s = pygame.Surface((size, size))
        s.fill((0, 0, 0))
        steps = max(6, int(radius / 2))
        for i in range(steps, 0, -1):
            f = i / steps                        # outer edge (1) toward the middle
            b = k * (1.0 - f) ** 1.6
            pygame.draw.circle(s, (int(color[0] * b), int(color[1] * b), int(color[2] * b)), (c, c), radius * f)
        out.append(s)
    return out if levels > 1 else out[0]


class Sounds:
    """A scene's sound effects, paced: a stomp that pops ten bubbles makes a few snaps, not a din."""

    def __init__(self):
        self.last = {}

    def play(self, name, volume=1.0, gap=0.06):
        now = time.monotonic()
        if now - self.last.get(name, -1e9) < gap:
            return False
        self.last[name] = now
        sound.play(name, volume)
        return True


class Bins:
    """Points bucketed on a grid, for "what's near here" without checking everything."""

    def __init__(self, cell):
        self.cell = float(cell)
        self.bins = {}

    def add(self, i, x, y):
        self.bins.setdefault((int(x // self.cell), int(y // self.cell)), []).append(i)

    def near(self, x, y, r):
        c = self.cell
        out = []
        for gx in range(int((x - r) // c), int((x + r) // c) + 1):
            for gy in range(int((y - r) // c), int((y + r) // c) + 1):
                out.extend(self.bins.get((gx, gy), ()))
        return out
