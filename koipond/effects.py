import math

import pygame

from .camera import ADULT, COCO_IDS, KID, TOY
from .people import POINTER
from .ui import text

LABELS = {v: k for k, v in COCO_IDS.items()}


LABELS[TOY] = "toy"
BODY = (0, -1, KID, ADULT)


class Effects:
    def __init__(self):
        self.popped = {}
        self.halo = pygame.Surface((180, 180))
        for r in range(90, 0, -3):
            b = (90-r)//2
            pygame.draw.circle(self.halo, (b, b, b//2), (90, 90), r)

    def draw(self, surf, people, now, level):
        self.popped = {k: t for k, t in self.popped.items() if t > now}
        for p in people:
            moving = math.hypot(p.vx, p.vy) > 15
            if p.cls in (POINTER, 33, 36, 87, TOY):
                surf.blit(self.halo, (p.x-90, p.y-90), special_flags=pygame.BLEND_ADD)
                if moving:
                    pygame.draw.circle(surf, (255, 240, 173), (p.x, p.y), 70, 2)
            if p.cls > 0 and p.cls not in BODY:
                text(surf, LABELS.get(p.cls, f"Object {p.cls}"), (p.x, max(14, p.y-p.r-15)), 20)
            if p.cls not in BODY or p.kind != "kid":
                continue
            radius = max(32, int(p.r))
            pygame.draw.circle(surf, (129, 250, 236), (p.x, p.y), radius, 3)
            for i in range(4 + 4*int(moving) + int(5*level)):
                key = p.pid, i
                if key in self.popped:
                    continue
                angle = now*1.4 + i*2.4
                d = radius + 22 + (i % 3)*12
                x, y = p.x+d*math.cos(angle), p.y+d*math.sin(angle)
                if any(q is not p and q.cls in BODY and math.hypot(q.x-x, q.y-y) < q.r+10 for q in people):
                    self.popped[key] = now + 1
                    pygame.draw.circle(surf, (255, 255, 255), (x, y), 16, 2)
                    continue
                pygame.draw.circle(surf, (158, 212, 255), (x, y), 10, 2)
                pygame.draw.circle(surf, (255, 255, 255), (x-3, y-4), 2)
