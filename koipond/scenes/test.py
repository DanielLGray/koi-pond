"""Floor test pattern:  koi-pond scene test

For setting up the projector on your actual floor. What to look at:
  * the grey steps: the first one you can tell apart from the unlit floor is your real black
    level (in a dark room, ideally the second or third step)
  * the colour swatches: on wood, blues and purples go dark and whites go tan
  * the line widths: the thinnest one you can see from standing height
  * the checkerboards: adjust the projector's focus until the finest one is crisp
  * the corner brackets: they should sit inside the area the camera can see. They're numbered
    1-4 for setting up a Brio or NoIR (tools/floor_input.py --setup)
  * stand on the floor: a ring follows each person the camera tracks (checks calibration),
    labelled KID or ADULT with the size the camera sees (for `koi-pond teach`)
  * click, scroll and type: each mouse button and key shows where it lands (checks
    input.mouse_rotate)
"""
from __future__ import annotations

import math

import pygame

from .common import Scene, lw

SWATCHES = [("white", (255, 255, 255)), ("yellow", (255, 235, 60)), ("orange", (255, 140, 30)),
            ("red", (230, 50, 40)), ("pink", (255, 120, 180)), ("purple", (150, 60, 220)),
            ("blue", (40, 80, 230)), ("cyan", (60, 220, 240)), ("green", (60, 210, 90)),
            ("koi red", (226, 64, 32)), ("gold", (240, 190, 58)), ("grey", (128, 128, 128))]


def corner_points(size):
    """Where the numbered corner brackets 1-4 sit (pixels): 16 px in at 960x540. The Brio / NoIR
    setup and the radar's `floor` use them to line up with the projection."""
    W, H = size
    m = 16 * min(W, H) / 540
    return [(m, m), (W - m, m), (W - m, H - m), (m, H - m)]


class TestPattern(Scene):
    name = "test"
    title = "Floor test"

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        self.surface = cfg["floor"]["surface"]
        self.people = []
        self.marks = []    # [x, y, label, age]: recent clicks and key presses
        self.bg = self._static()
        self.target = None
        self.error = None

    def _static(self):
        from ..ui import text

        W, H, u = self.w, self.h, self.unit
        s = pygame.Surface((W, H))
        s.fill((0, 0, 0))
        m = 16 * u
        text(s, f"FLOOR TEST  -  surface: {self.surface}  -  'koi-pond scene koi' to go back",
             (W / 2, m + 12 * u), int(26 * u), (230, 230, 230))
        # Grey steps
        n = 16
        x0, x1 = m * 2, W - m * 2
        y = 60 * u
        bw = (x1 - x0) / n
        for i in range(n):
            v = round(255 * i / (n - 1))
            pygame.draw.rect(s, (v, v, v), (x0 + i * bw, y, bw - 2 * u, 56 * u))
            text(s, str(v), (x0 + (i + 0.5) * bw, y + 70 * u), int(18 * u), (200, 200, 200))
        # Colour swatches
        y = 160 * u
        bw = (x1 - x0) / len(SWATCHES)
        for i, (name, col) in enumerate(SWATCHES):
            pygame.draw.rect(s, col, (x0 + i * bw, y, bw - 4 * u, 70 * u), border_radius=int(6 * u))
            text(s, name, (x0 + (i + 0.5) * bw, y + 84 * u), int(17 * u), (200, 200, 200))
        # Line widths (canvas pixels)
        y = 280 * u
        for i, wpx in enumerate((1, 2, 3, 4, 6, 8)):
            x = x0 + i * 70 * u
            pygame.draw.line(s, (255, 255, 255), (x, y), (x, y + 120 * u), wpx)
            text(s, f"{wpx}px", (x, y + 134 * u), int(18 * u), (200, 200, 200))
        text(s, f"scenes use {lw(self, 2)}px lines", (x0 + 200 * u, y + 160 * u), int(20 * u), (230, 230, 120))
        # Focus checkerboards (1 px and 3 px)
        for j, cell in enumerate((1, 3)):
            cx, cy, size = x0 + 470 * u + j * 150 * u, y, int(120 * u)
            patch = pygame.Surface((size, size))
            for yy in range(0, size, cell):
                for xx in range(0, size, cell):
                    if ((xx // cell) + (yy // cell)) % 2 == 0:
                        patch.fill((255, 255, 255), (xx, yy, cell, cell))
            s.blit(patch, (cx, cy))
            text(s, f"focus {cell}px", (cx + size / 2, cy + size + 14 * u), int(18 * u), (200, 200, 200))
        # Text sizes
        for i, size in enumerate((18, 24, 32, 44)):
            text(s, f"Text {size}", (x0 + 820 * u, y + 10 * u + i * 34 * u), int(size * u), (255, 255, 255),
                 anchor="midleft")
        # Corner brackets + centre cross
        L = 40 * u
        t = lw(self, 2)
        # (numbered 1-4 going round: tools/floor_input.py --setup asks for them in that order)
        for n, (cx, cy, sx, sy) in ((1, (m, m, 1, 1)), (2, (W - m, m, -1, 1)), (3, (W - m, H - m, -1, -1)),
                                    (4, (m, H - m, 1, -1))):
            pygame.draw.line(s, (255, 220, 60), (cx, cy), (cx + sx * L, cy), t)
            pygame.draw.line(s, (255, 220, 60), (cx, cy), (cx, cy + sy * L), t)
            text(s, str(n), (cx + sx * L * 0.75, cy + sy * L * 0.85), int(34 * u), (255, 220, 60))
        pygame.draw.line(s, (255, 220, 60), (W / 2 - L / 2, H - 50 * u), (W / 2 + L / 2, H - 50 * u), t)
        pygame.draw.line(s, (255, 220, 60), (W / 2, H - 50 * u - L / 2), (W / 2, H - 50 * u + L / 2), t)
        return s

    def _mark(self, x, y, label):
        self.marks.append([x, y, label, 0.0])
        self.marks = self.marks[-12:]

    def poke(self, x, y):
        self._mark(x, y, "TOUCH")
        if self.target and not self.pose_target:
            self.error = round(math.dist((x, y), self.target[:2]), 1)
            self.say(f"Touch error {self.error:g} px", 4)
            self.target = None

    def press(self, x, y, button):
        if button in (1, 3):
            self.target = x, y, self.now + 15
            self.pose_target = button == 3
        self._mark(x, y, {1: "LEFT", 2: "MIDDLE", 3: "RIGHT"}.get(button, f"BUTTON {button}"))

    def scroll(self, x, y, dy):
        self._mark(x, y, f"WHEEL {'+' if dy > 0 else ''}{dy}")

    def splash(self, x, y, strength=0.6):
        self._mark(x, y, "KEY")

    def mash(self):
        self._mark(self.w / 2, self.h / 2, "MASH!")

    def update(self, dt, people, now):
        from ..people import median

        self.now = now
        if self.target and now > self.target[2]:
            self.target = None
        if self.target and self.pose_target and now >= self.target[2] - 12 and getattr(self, "feet", []):
            self.error = round(min(math.dist(pt, self.target[:2]) for pt in self.feet), 1)
            self.say(f"Foot error {self.error:g} px", 4)
            self.target = None
        self.people = []
        for p in people:
            label = ""
            if p.cls == -2:
                label = "MOUSE"
            elif p.kind:
                label = ("ADULT" if p.kind == "adult" else "KID") + (f" {median(p.sizes):.2f}" if p.sizes else "")
            elif p.sizes:
                label = f"size {median(p.sizes):.2f}"
            self.people.append((p.x, p.y, p.r, label))
        for m in self.marks:
            m[3] += dt
        self.marks = [m for m in self.marks if m[3] < 2.0]

    def draw(self, surf):
        from ..ui import text

        surf.blit(self.bg, (0, 0))
        u = self.unit
        for x, y, r, label in self.people:  # where the camera thinks each person is
            pulse = 1.0 + 0.08 * math.sin(self.now * 6)
            pygame.draw.circle(surf, (255, 220, 60), (x, y), r * pulse, lw(self, 2))
            pygame.draw.circle(surf, (255, 220, 60), (x, y), 4 * u)
            if label:
                text(surf, label, (x, y - r - 16 * u), int(24 * u), (255, 220, 60))
        if self.target:
            x, y, _ = self.target
            pygame.draw.circle(surf, (255, 200, 30), (x, y), int(24*u), 4)
            text(surf, "Stand here" if self.pose_target else "Step here", (x, y-38*u), 26)
        for x, y, label, age in self.marks:
            k = 1.0 - age / 2.0
            col = (int(120 * k + 40), int(230 * k + 20), int(255 * k))
            pygame.draw.circle(surf, col, (x, y), (10 + 30 * age) * u, lw(self, 2))
            text(surf, label, (x, y + 26 * u), int(22 * u), col)

    def gauges(self):
        # One observation per step, even if the test pattern stays up for hours.
        error, self.error = self.error, None
        return {"touch_error_px": error} if error is not None else {}

    def state(self):
        return {"people": [[round(x), round(y), label] for x, y, _, label in self.people]}
