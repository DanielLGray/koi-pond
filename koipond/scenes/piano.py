import numpy as np
import pygame

from .common import Scene
from ..sound import waveform
from ..ui import text


class Piano(Scene):
    name, title = "piano", "Piano"

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        self.active = set()
        self.lit = [-1.] * 8
        self.notes = []
        if pygame.mixer.get_init() == (22050, -16, 2):
            t = np.arange(22050)/22050
            for step in (0, 2, 4, 5, 7, 9, 11, 12):
                phase = 2*np.pi*261.63*2**(step/12)*t
                self.notes.append(waveform(.18*(np.sin(phase)+.3*np.sin(2*phase))*np.exp(-5*t)))

    def poke(self, x, y):
        i = min(7, max(0, int(8*x/self.w)))
        self.lit[i] = self.now + .25
        if self.notes:
            self.notes[i].play()
        self.count("notes")

    def update(self, dt, people, now):
        self.now = now
        keys = {int(8*x/self.w) for x, y in getattr(self, "hands", []) if 0 <= x < self.w}
        for i in keys - self.active:
            self.poke((i+.5)*self.w/8, 0)
        self.active = keys

    def draw(self, surf):
        surf.fill((8, 18, 38))
        w = self.w/8
        for i, label in enumerate("CDEFGABC"):
            lit = i in self.active or self.lit[i] > self.now
            pygame.draw.rect(surf, (85, 237, 196) if lit else (220, 229, 247),
                             (i*w+3, 5, w-6, self.h-10), border_radius=12)
            text(surf, label, ((i+.5)*w, self.h*.83), 34, (19, 46, 75))
