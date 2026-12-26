"""Find it! A learning game: colours, shapes, letters and numbers, with a voice.

A few big things lie on the floor - red, blue and yellow spots, or a triangle, a star and a square,
or letters, or numbers - and a voice asks for one: "Find the triangle!" Step on it (or click it)
and it bursts into stars: "Yes! That's the triangle!" Step on another and the voice just says what
that one is, and asks again. Nothing is ever wrong or lost; a hint glows if nobody finds it for a
while. The voice only talks while someone is there (or someone is using the mouse or keyboard):
an empty room stays quiet.
"""
from __future__ import annotations

import math

import pygame

from .. import voice
from ..ui import render
from .common import Scene, disc, poly
from .toys import Sounds, star, walkers

COLORS = {"red": (232, 52, 52), "blue": (48, 112, 240), "yellow": (250, 214, 40), "green": (52, 190, 80),
          "orange": (250, 140, 30), "purple": (160, 80, 220), "pink": (250, 120, 190), "white": (240, 240, 240)}
SHAPES = ("circle", "square", "triangle", "star", "heart", "diamond")
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
NUMBERS = "123456789"


def prompt(topic, item):
    if topic == "colors":
        return f"Find {item}!"
    if topic == "shapes":
        return f"Find the {item}!"
    if topic == "letters":
        return f"Find the letter {item}!"
    return f"Find number {item}!"


def name_of(topic, item):
    if topic == "colors":
        return f"{item}"
    if topic == "shapes":
        return f"a {item}"
    if topic == "letters":
        return f"the letter {item}"
    return f"number {item}"


class Target:
    __slots__ = ("item", "x", "y", "r", "color", "pop", "wiggle", "phase", "gone")

    def __init__(self, item, x, y, r, color, phase):
        self.item, self.x, self.y, self.r, self.color = item, x, y, r, color
        self.pop = 0.0          # >0: bursting (found), counting down to 0
        self.wiggle = 0.0       # >0: shaking its head (not this one)
        self.phase = phase
        self.gone = False       # burst and gone


class Learn(Scene):
    name, title = "learn", "Find it!"
    ROUND_GAP = 2.6      # after a find, the next round starts this much later
    REPEAT_S = 12.0      # ask again after this long with no find
    HINT_S = 24.0        # ...and glow the answer after this long
    QUIET_S = 10.0       # talk only if someone was there in the last 10 s

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        lc = cfg.get("learn", {})
        self.topics = list(lc.get("topics") or ["colors", "shapes", "letters", "numbers"])
        self.n = int(lc.get("targets", 4))
        self.topic_i = self.rng.randrange(len(self.topics))
        self.targets = []
        self.answer = None
        self.asked_at = -1e9
        self.next_round = 0.0
        self.round_start = 0.0
        self.last_person = -1e9
        self.on = {}             # pid -> (target index, since)
        self.sparks = []         # [x, y, vx, vy, life, color]
        self.sounds = Sounds()
        self.found = 0
        self.last_said = ""
        self.pending_ask = None
        voice.prepare([prompt(t, i) for t in self.topics for i in self._items(t)][:120])

    # ------------------------------------------------------------------ rounds
    def _items(self, topic):
        if topic == "colors":
            return list(COLORS)[:7]
        if topic == "shapes":
            return list(SHAPES)
        if topic == "letters":
            return list(LETTERS)
        return list(NUMBERS)

    def _layout(self, n):
        """n well-spaced spots inside the picture (a row, or two rows)."""
        w, h = self.w, self.h
        cols = n if n <= 3 else (n + 1) // 2
        rows = 1 if n <= 3 else 2
        spots = []
        for i in range(n):
            r_, c_ = divmod(i, cols)
            k = cols if r_ < rows - 1 else n - cols * (rows - 1)
            x = w * (c_ + 0.5) / k
            y = h * (r_ + 0.5) / rows
            spots.append((x + self.rng.uniform(-0.04, 0.04) * w, y + self.rng.uniform(-0.05, 0.05) * h))
        self.rng.shuffle(spots)
        return spots

    def count_now(self):
        """How many to choose from: the config's, fewer for a child who keeps touching the wrong one
        (play.py), more for one who never does (2 to 6)."""
        return max(2, min(6, int(round(self.n / self.ease))))

    def new_round(self, now):
        self.topic_i = (self.topic_i + 1) % len(self.topics)
        topic = self.topics[self.topic_i]
        n = self.count_now()
        items = self.rng.sample(self._items(topic), min(n, len(self._items(topic))))
        cell = min(self.w / max(2, (n + 1) // 2 if n > 3 else n), self.h / (2 if n > 3 else 1))
        r = 0.34 * cell
        palette = list(COLORS.values())
        self.targets = []
        for k, (item, (x, y)) in enumerate(zip(items, self._layout(len(items)))):
            color = COLORS[item] if topic == "colors" else palette[(k * 3 + self.found) % len(palette)]
            self.targets.append(Target(item, x, y, r, color, self.rng.uniform(0, math.tau)))
        self.answer = self.rng.randrange(len(self.targets))
        self.topic = topic
        self.round_start = now
        self.asked_at = -1e9
        self.on = {}
        self.ask(now)

    def ask(self, now):
        self.asked_at = now
        if now - self.last_person < self.QUIET_S:
            self.speak(prompt(self.topic, self.targets[self.answer].item))
        else:
            self.pending_ask = True     # (say it when someone comes)

    def speak(self, text):
        self.last_said = text
        voice.say(text)

    # ------------------------------------------------------------------ touching
    def touch(self, i, now):
        t = self.targets[i]
        if self.answer is None or t.pop > 0 or t.gone:
            return
        if i == self.answer:
            t.pop = 1.0
            self.found += 1
            self.count("found")
            self.sounds.play("cheer", 0.9, gap=0.5)
            self.speak(f"Yes! That's {name_of(self.topic, t.item)}!")
            for _ in range(26):
                a = self.rng.uniform(0, math.tau)
                v = self.rng.uniform(80, 260) * self.unit
                self.sparks.append([t.x, t.y, math.cos(a) * v, math.sin(a) * v, 1.0, t.color])
            self.answer = None
            self.next_round = now + self.ROUND_GAP
        elif t.wiggle <= 0:
            t.wiggle = 0.75
            self.count("other")
            self.sounds.play("boing", 0.5, gap=0.4)
            self.speak(f"That's {name_of(self.topic, t.item)}. "
                       + prompt(self.topic, self.targets[self.answer].item))
            self.asked_at = now

    def hit(self, x, y):
        for i, t in enumerate(self.targets):
            if math.hypot(x - t.x, y - t.y) <= t.r * 1.05:
                return i
        return None

    def poke(self, x, y):
        self.last_person = self.now
        i = self.hit(x, y)
        if i is not None:
            self.touch(i, self.now)

    def mash(self):
        self.last_person = self.now
        if self.answer is not None and self.now - self.asked_at > 2.0:
            self.ask(self.now)        # mashing the keyboard: say it again
        self.count("mashes")

    # ------------------------------------------------------------------ the game
    def update(self, dt, people, now):
        self.now = now
        if not self.targets:
            self.new_round(now)
        feet = walkers(self, people)
        if feet or self.pointer is not None:
            if now - self.last_person >= self.QUIET_S and self.pending_ask and self.answer is not None:
                self.pending_ask = False
                self.last_person = now
                self.ask(now)
            self.last_person = now
        # Standing on a target for a moment (not just passing over it) touches it, once
        here = {}
        for p in feet:
            i = self.hit(p.x, p.y)
            if i is None:
                continue
            j, since, done = self.on.get(p.pid, (None, now, False))
            if j != i:
                since, done = now, False
            if not done and now - since >= 0.35:
                self.touch(i, now)
                done = True
            here[p.pid] = (i, since, done)
        self.on = here
        for t in self.targets:
            t.wiggle = max(0.0, t.wiggle - dt)
            if t.pop > 0:
                t.pop = max(0.0, t.pop - dt / 0.8)
                t.gone = t.pop == 0.0
        for s in self.sparks:
            s[0] += s[2] * dt
            s[1] += s[3] * dt
            s[2] *= 0.97
            s[3] = s[3] * 0.97 + 60 * self.unit * dt
            s[4] -= dt / 1.2
        self.sparks = [s for s in self.sparks if s[4] > 0]
        if self.answer is None and now >= self.next_round:
            self.new_round(now)
        elif self.answer is not None and now - self.asked_at >= self.REPEAT_S:
            self.ask(now)

    # ------------------------------------------------------------------ drawing
    def _shape(self, surf, kind, x, y, r, color):
        aa = self.aa
        if kind == "circle":
            disc(surf, color, (x, y), r * 0.85, aa)
        elif kind == "square":
            s = r * 1.45
            pygame.draw.rect(surf, color, (x - s / 2, y - s / 2, s, s), border_radius=int(r * 0.12))
        elif kind == "triangle":
            poly(surf, color, [(x, y - r * 0.9), (x + r * 0.95, y + r * 0.7), (x - r * 0.95, y + r * 0.7)], aa)
        elif kind == "star":
            poly(surf, color, star(x, y, r * 0.95, 0.45), aa)
        elif kind == "diamond":
            poly(surf, color, [(x, y - r * 0.95), (x + r * 0.7, y), (x, y + r * 0.95), (x - r * 0.7, y)], aa)
        elif kind == "heart":
            pts = []
            for k in range(48):
                a = math.tau * k / 48
                hx = 16 * math.sin(a) ** 3
                hy = -(13 * math.cos(a) - 5 * math.cos(2 * a) - 2 * math.cos(3 * a) - math.cos(4 * a))
                pts.append((x + hx * r / 17.5, y + hy * r / 17.5 - r * 0.05))
            poly(surf, color, pts, aa)

    def draw(self, surf):
        surf.fill((10, 16, 30))
        now = self.now
        hint = self.answer is not None and now - self.round_start >= self.HINT_S / self.ease
        for i, t in enumerate(self.targets):
            if t.gone:
                continue
            k = 1.0 + 0.04 * math.sin(now * 1.6 + t.phase)          # breathing gently
            if t.pop > 0:
                k *= 1.0 + 0.6 * (1.0 - t.pop)
            # (a slow head-shake, 2 a second: faster, a red one's edge crossing back and forth counts
            # as a flashing red - photosensitive seizures, tools/flashcheck.py)
            dx = math.sin(t.wiggle * 4 * math.pi) * t.r * 0.1 if t.wiggle > 0 else 0.0
            x, y, r = t.x + dx, t.y, t.r * k
            if hint and i == self.answer:
                # a soft halo, slowly: 0.5 Hz (well clear of anything that could flash)
                glow = 0.5 + 0.5 * math.sin(now * math.pi)
                disc(surf, (int(40 + 60 * glow),) * 3, (x, y), r * 1.18)
            if self.topic == "colors":
                disc(surf, t.color, (x, y), r * 0.9, self.aa)
            elif self.topic == "shapes":
                self._shape(surf, t.item, x, y, r, t.color)
            else:
                disc(surf, t.color, (x, y), r * 0.92, self.aa)
                img = render(t.item, int(r * 1.25), (20, 24, 40))
                surf.blit(img, img.get_rect(center=(int(x), int(y + r * 0.04))))
        for x, y, _, _, life, color in self.sparks:
            pygame.draw.polygon(surf, color, star(x, y, 9 * self.unit * (0.5 + life), 0.45))
        if self.answer is not None:
            # for grown-ups reading along: what's being asked, small, at the top
            img = render(prompt(self.topic, self.targets[self.answer].item), int(22 * self.unit), (200, 210, 225))
            surf.blit(img, img.get_rect(midtop=(self.w // 2, int(8 * self.unit))))

    def gauges(self):
        return {"found": self.found}

    def state(self):
        return {"topic": getattr(self, "topic", None), "found": self.found,
                "answer": None if self.answer is None else self.targets[self.answer].item}
