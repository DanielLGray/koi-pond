"""Keeping the projector's light out of children's eyes.

A projector a couple of metres up shines down past everyone standing on the floor. A child who
looks up looks straight into the lens - and a toddler will. Commercial floor projectors and
research systems blank the part of the picture that would land on someone's face; this does the
same.

The light that lands on a head is the light that would have lit the floor where that head's
shadow falls. Light leaves the lens at L (height Hp over the floor) and goes in straight lines, so
a point at height z above floor spot S is lit by the ray that would have reached the floor at

    L + (S - L) * Hp / (Hp - z)

- further out from the projector than S, the more so the higher z is. So for each person the pond
blacks out a short streak of the picture: where their head's shadow falls, from below their eyes to
the top of their head, a little wider than a head (more when they run: the camera is a moment
behind). On the floor that is mostly where their own shadow already is, so it is hardly seen; on
their face it is the difference between a pleasant glow and a bright lamp in the eyes.

What it needs:
  * where the projector is: its height (glare.projector_height_m; by default the camera's,
    camera.height_m) and the spot on the floor straight under the lens - by default the spot under
    the camera (calibration knows that), moved glare.projector_out_m toward the middle of the picture
    (a projector on an arm sticks out further from the wall than a camera on the wall), or set it
    outright with glare.projector_at = [x, y] (fractions of the picture: [0.5, -0.1] is a little
    beyond the middle of the top edge)
  * how tall each person is: the camera works it out when it can see their whole height (a camera on a
    wall usually can). Without a measurement or specific physical class, cover both height ranges.

The floor test scene (koi-pond scene test) draws the blacked-out patches as red rings instead: stand
in the picture and look at your head's shadow - it should be inside the ring.
"""
from __future__ import annotations

import logging
import math

import numpy as np

from .camera import ADULT, BODY, KID

log = logging.getLogger("koipond.glare")

HEAD_M = 0.11              # a head's radius, with room to spare (m)
# How tall, when the camera hasn't measured them (metres: the lowest eyes to the highest head)
KID_M = (0.70, 1.40)
ADULT_M = (1.35, 1.95)
PET_M = (0.25, 0.70)
PETS = (16, 17)            # COCO cat, dog
LATE_S = 0.08              # how far behind where someone is the camera may still be (prediction's error)


class GlareShield:
    def __init__(self, cfg, cam_cfg, mapper, size):
        self.cfg, self.cam_cfg, self.mapper = cfg, cam_cfg, mapper
        self.size = tuple(size)
        self._for = None
        self._geo = None
        self.patches = []          # the last frame's (x, y, r), pond pixels
        self.warned = False

    # ------------------------------------------------------------------ where the projector is
    def geometry(self):
        """(projector's floor spot (x, y), its height, pond pixels per metre), or None."""
        H = self.mapper.H
        key = (id(H), tuple(H[2]), self.mapper.calibrated)
        if key == self._for:
            return self._geo
        self._for = key
        self._geo = None
        if not self.mapper.calibrated:
            return None
        from .geometry import camera_pose
        pose = camera_pose(H, self.mapper.cam_size, self.cam_cfg.get("hfov", 66.0))
        if pose is None:
            if not self.warned:
                log.warning("Glare shield off: the calibration doesn't say where the camera is (set "
                            "glare.projector_at to say where the projector is)")
                self.warned = True
            if not self.cfg.get("projector_at"):
                return None
        cam_h = float(self.cam_cfg.get("height_m", 2.4))
        W, Hh = self.size
        if pose is not None:
            per_m = pose["height"] / max(0.5, cam_h)
        else:
            per_m = W / 2.2                                 # (a typical picture: 2.2 m across)
        at = self.cfg.get("projector_at") or []
        if len(at) == 2:
            L = np.array([float(at[0]) * W, float(at[1]) * Hh])
        else:
            L = np.array(pose["nadir"], dtype=np.float64)
            out = float(self.cfg.get("projector_out_m", 0.0)) * per_m
            towards = np.array([W / 2.0, Hh / 2.0]) - L
            n = float(np.hypot(*towards))
            if out and n > 1e-6:
                L = L + towards / n * out
        hp = float(self.cfg.get("projector_height_m", 0.0)) or cam_h
        self._geo = ((float(L[0]), float(L[1])), hp * per_m, per_m)
        log.info("Glare shield: the projector is %.2f m up, over (%.0f, %.0f) on the picture",
                 hp, L[0], L[1])
        return self._geo

    # ------------------------------------------------------------------ what to black out
    @staticmethod
    def heights(p):
        """The range of heights (m) to keep dark for this person: below the eyes to above the head."""
        if p.cls in PETS:
            return PET_M
        h = getattr(p, "height_m", 0.0) or 0.0
        if h:
            return 0.75 * h, 1.1 * h + 0.03
        # p.kind is the gameplay audience. A parent can change it from the phone.
        if p.cls == ADULT:
            return ADULT_M
        if p.cls == KID:
            return KID_M
        return KID_M[0], ADULT_M[1]

    def update(self, people):
        """The patches of picture that would land on someone's head, as (x, y, radius) in pond
        pixels: circles along the streak from the lowest to the highest point."""
        self.patches = []
        if not self.cfg.get("enabled", True):
            return self.patches
        geo = self.geometry()
        if geo is None:
            return self.patches
        (lx, ly), hp, per_m = geo
        W, Hh = self.size
        for p in people:
            if not (p.cls in BODY or p.cls in PETS or p.cls in (KID, ADULT)):
                continue        # (the mouse, a ball, a hand)
            lo, hi = self.heights(p)
            speed = math.hypot(getattr(p, "vx", 0.0), getattr(p, "vy", 0.0))
            head = HEAD_M * per_m + min(0.3 * per_m, speed * LATE_S)
            sx, sy = p.x - lx, p.y - ly
            z = lo * per_m
            top = min(hi * per_m, 0.96 * hp)            # (a head above the lens can't be lit)
            if z >= top:
                continue
            # enough circles that each overlaps the next
            k0, k1 = hp / (hp - z), hp / (hp - top)
            # Radius grows with projection scale. Space samples by radius even when
            # the unknown-height range reaches almost to the lens.
            distance = math.hypot(sx, sy)
            ratio = math.log1p(head / max(1.0, distance))
            n = max(2, min(64, math.ceil(math.log(k1 / k0) / ratio) + 1))
            for i in range(n):
                k = k0 * (k1 / k0) ** (i / (n - 1))
                cx, cy, r = lx + sx * k, ly + sy * k, head * k
                if -r < cx < W + r and -r < cy < Hh + r:
                    self.patches.append((cx, cy, r))
        return self.patches

    def draw(self, canvas, show=False):
        """Black out the patches (show=True: red rings instead, for checking them on the floor)."""
        if not self.patches:
            return
        import pygame
        for x, y, r in self.patches:
            if show:
                pygame.draw.circle(canvas, (255, 40, 40), (int(x), int(y)), max(3, int(r)), 3)
            else:
                pygame.draw.circle(canvas, (0, 0, 0), (int(x), int(y)), max(2, int(r)))
