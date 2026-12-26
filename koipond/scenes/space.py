"""An orrery with passing meteors."""
import math

import pygame

from .common import Scene


class Space(Scene):
    name, title = "space", "Space"

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        self.stars = [(self.rng.randrange(self.w), self.rng.randrange(self.h), self.rng.random())
                      for _ in range(160)]
        self.trails = []
        self.wait = 0
        self.present = set()

    def poke(self, x, y):
        self.trails.append((x, y, self.now))
        self.trails = self.trails[-40:]
        self.count("shooting_stars")

    def hear(self, kind, value):
        """Singing sends shooting stars: high notes high in the sky."""
        if kind != "voice":
            return super().hear(kind, value)
        from .common import pitch_place
        if self.rng.random() < 0.5:
            self.poke(self.rng.random() * self.w, self.h * (0.75 - 0.6 * pitch_place(value[0])))

    def update(self, dt, people, now):
        self.now = now
        self.wait -= dt
        if self.wait <= 0:
            self.wait = 2 / (1 + 6 * getattr(self, "level", 0))
            self.poke(self.rng.random()*self.w, self.rng.random()*self.h*.5)
        for p in people:
            if p.pid not in self.present:
                self.poke(p.x, p.y)
        self.present = {p.pid for p in people}
        self.trails = [t for t in self.trails if now - t[2] < 1.4]

    def draw(self, surf):
        surf.fill((5, 7, 29))
        for x, y, phase in self.stars:
            b = int(155 + 75 * math.sin(self.now * 2 + phase * 6))
            pygame.draw.circle(surf, (b, b, 240), (x, y), 1 + int(phase > .9))
        cx, cy = self.w // 2, self.h // 2
        for i in range(24):
            a = i * 2.4 + self.now * .23
            pos = cx + .43*self.w*math.cos(a), cy + .43*self.h*math.sin(a)
            pygame.draw.circle(surf, (165, 147, 139), pos, 2 + i % 4)
        pygame.draw.circle(surf, (255, 208, 104), (cx, cy), int(28*self.unit))
        for i in range(3 + int(4*getattr(self, "level", 0))):
            a = i*2.4 + self.now/(i+2)
            r = (.11 + i*.044)
            x, y = cx + self.w*r*math.cos(a), cy + self.h*r*math.sin(a)
            color = [(100, 208, 225), (245, 139, 96), (170, 133, 242)][i % 3]
            radius = max(4, int((10 + i%3 * 6)*self.unit))
            pygame.draw.circle(surf, color, (x, y), radius)
            if i % 3 == 2:
                pygame.draw.ellipse(surf, (253, 212, 174), (x-2*radius, y-radius/3, 4*radius, radius*.7), 2)
        for x, y, born in self.trails:
            t = self.now - born
            for j in range(12):
                k = (t - j*.012)*self.unit
                pygame.draw.circle(surf, (250-j*18, 250-j*16, 255-j*10),
                                   (x+460*k, y+230*k), max(1, 4-j//3))
