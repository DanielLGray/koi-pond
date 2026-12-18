"""The grown-ups' weather badge: a floating circle with the temperature in the middle and the
day's weather turning slowly round the rim.

It drifts beside whichever grown-up the camera sees (on the side toward the middle of the floor,
so it stays in the picture), and the middle turns to face them. The rim text needs no facing:
it goes round, so every word passes the near side, where it reads the right way up. It fades
away a couple of seconds after the grown-up leaves.
"""
from __future__ import annotations

import math

import pygame

from .ui import font as font_of
from .weather import clock_text, clock_trusted, ring_items

ACCENT = {"sun": (255, 214, 110), "partly": (255, 214, 110), "moon": (210, 220, 255),
          "partly_night": (210, 220, 255), "cloud": (225, 232, 240), "fog": (225, 232, 240),
          "rain": (140, 200, 255), "drizzle": (140, 200, 255), "snow": (235, 245, 255),
          "storm": (255, 225, 110), None: (235, 240, 245)}
SUN, MOON, CLOUD, RAIN, SNOW, BOLT = ((255, 208, 80), (250, 240, 200), (236, 240, 246), (120, 190, 255),
                                      (245, 250, 255), (255, 225, 90))
TEXT = (255, 246, 228)
SEP = "  \u2022  "


def _cloud(s, cx, cy, r, col=CLOUD):
    for dx, dy, k in ((-0.55, 0.12, 0.5), (0.0, -0.2, 0.68), (0.6, 0.14, 0.46)):
        pygame.draw.circle(s, col, (cx + dx * r, cy + dy * r), k * r)
    pygame.draw.rect(s, col, pygame.Rect(cx - 1.0 * r, cy + 0.1 * r, 2.0 * r, 0.52 * r), border_radius=int(0.26 * r))


def _sun(s, cx, cy, r):
    w = max(2, int(r * 0.2))
    for k in range(8):
        a = k * math.tau / 8
        pygame.draw.line(s, SUN, (cx + math.cos(a) * r * 1.35, cy + math.sin(a) * r * 1.35),
                         (cx + math.cos(a) * r * 1.8, cy + math.sin(a) * r * 1.8), w)
    pygame.draw.circle(s, SUN, (cx, cy), r)


def _moon(s, cx, cy, r):
    pygame.draw.circle(s, MOON, (cx, cy), r)
    pygame.draw.circle(s, (0, 0, 0, 0), (cx + 0.42 * r, cy - 0.3 * r), 0.82 * r)


def draw_icon(s, icon, cx, cy, r):
    """A weather picture centred on (cx, cy), about 2r wide."""
    if icon == "sun":
        _sun(s, cx, cy, r * 0.62)
    elif icon == "moon":
        _moon(s, cx, cy, r * 0.75)
    elif icon in ("partly", "partly_night"):
        (_sun if icon == "partly" else _moon)(s, cx + 0.42 * r, cy - 0.32 * r, r * 0.46)
        _cloud(s, cx - 0.12 * r, cy + 0.22 * r, r * 0.78)
    elif icon == "fog":
        w = max(2, int(r * 0.2))
        for k, dx in ((-0.45, 0.0), (0.0, 0.18), (0.45, -0.12)):
            pygame.draw.line(s, CLOUD, (cx - 0.9 * r + dx * r, cy + k * r), (cx + 0.9 * r + dx * r, cy + k * r), w)
    else:
        top = cy - 0.28 * r if icon in ("rain", "drizzle", "snow", "storm") else cy
        _cloud(s, cx, top, r * 0.82, (200, 208, 220) if icon == "storm" else CLOUD)
        y0 = top + 0.62 * r
        if icon == "rain":
            for dx in (-0.5, 0.0, 0.5):
                pygame.draw.line(s, RAIN, (cx + dx * r, y0), (cx + (dx - 0.18) * r, y0 + 0.45 * r), max(2, int(r * 0.13)))
        elif icon == "drizzle":
            for dx in (-0.5, 0.0, 0.5):
                pygame.draw.circle(s, RAIN, (cx + dx * r, y0 + 0.2 * r), max(2, r * 0.09))
        elif icon == "snow":
            for dx in (-0.5, 0.0, 0.5):
                pygame.draw.circle(s, SNOW, (cx + dx * r, y0 + 0.22 * r), max(2, r * 0.11))
        elif icon == "storm":
            b = [(cx + 0.05 * r, y0 - 0.05 * r), (cx - 0.25 * r, y0 + 0.3 * r), (cx - 0.02 * r, y0 + 0.3 * r),
                 (cx - 0.2 * r, y0 + 0.62 * r), (cx + 0.28 * r, y0 + 0.18 * r), (cx + 0.04 * r, y0 + 0.18 * r),
                 (cx + 0.2 * r, y0 - 0.05 * r)]
            pygame.draw.polygon(s, BOLT, b)


def _fast(img):
    """rotozoom's output isn't in the screen's pixel format, which makes every blit ~5x slower."""
    try:
        return img.convert_alpha()
    except pygame.error:   # no display yet (tests)
        return img


class WeatherBadge:
    SPIN = 360.0 / 45.0     # degrees per second: once round every 45 s

    def __init__(self, size, wc, unit):
        self.w, self.h = size
        self.u = unit
        self.R = 0.15 * min(self.w, self.h) * float(wc["size"])
        self.band = 0.30 * self.R
        self.outer = self.R + self.band
        self.S = int(2 * self.outer + 8)
        self.x, self.y = self.w / 2, self.h / 2
        self.vx = self.vy = 0.0
        self.dir = -math.pi / 2
        self.alpha = 0.0
        self.spin = 0.0
        self.face = 0.0
        self.anchor = None
        self.lost = 0.0
        self.t = 0.0
        self.visible = False
        self._ring = self._center = None
        self._ring_key = self._center_key = "unset"
        self._ring_rot = (None, None)
        self._center_rot = (None, None)
        self._center_at = -1.0   # when the middle was last turned (it's re-rotated at most ~8x a second)
        self._clock_ok = (None, -1e9)   # (trusted?, when checked)

    # ------------------------------------------------------------------ motion
    def _target(self, ax, ay, ar):
        gap = ar + self.outer + 30 * self.u
        m = self.outer + 8 * self.u
        cx, cy = self.w / 2 - ax, self.h / 2 - ay
        base = math.atan2(cy, cx) if math.hypot(cx, cy) > 1 else self.dir
        for i, a in enumerate([self.dir] + [base + k * math.pi / 4 for k in (0, 1, -1, 2, -2, 3, -3, 4)]):
            if i == 0 and abs((a - base + math.pi) % math.tau - math.pi) > math.pi / 2:
                continue  # stay on the same side while it works, but not on the far side
            tx, ty = ax + math.cos(a) * gap, ay + math.sin(a) * gap
            if m <= tx <= self.w - m and m <= ty <= self.h - m:
                self.dir = a
                return tx, ty
        return (min(self.w - m, max(m, ax + math.cos(base) * gap)), min(self.h - m, max(m, ay + math.sin(base) * gap)))

    def update(self, dt, adults, always=False):
        """adults: the grown-ups on the floor (Person objects). always: show it anyway."""
        self.t += dt
        ids = {p.pid: p for p in adults}
        if self.anchor not in ids:
            if adults:
                self.anchor = min(adults, key=lambda p: p.born).pid
                self.lost = 0.0
            else:
                self.lost += dt
                if self.lost > 2.5:
                    self.anchor = None
        p = ids.get(self.anchor)
        self.visible = p is not None or self.anchor is not None or always
        if p is not None:
            tx, ty = self._target(p.x, p.y, p.r)
            want_face = math.degrees(math.atan2(p.x - self.x, p.y - self.y))
        elif always:
            tx = self.w / 2 + 0.25 * self.w * math.sin(self.t * 0.05)
            ty = self.h / 2 + 0.2 * self.h * math.sin(self.t * 0.037 + 1.0)
            want_face = 0.0
        else:
            tx, ty, want_face = self.x, self.y, self.face
        if self.alpha < 0.02 and self.visible:   # appear in place rather than flying in
            self.x, self.y, self.vx, self.vy = tx, ty, 0.0, 0.0
        k, c = 5.0, 4.5
        self.vx += (k * (tx - self.x) - c * self.vx) * dt
        self.vy += (k * (ty - self.y) - c * self.vy) * dt
        self.x += self.vx * dt
        self.y += self.vy * dt
        d = (want_face - self.face + 180.0) % 360.0 - 180.0
        self.face = (self.face + d * min(1.0, dt * 2.5)) % 360.0
        self.alpha += ((1.0 if self.visible else 0.0) - self.alpha) * min(1.0, dt * 2.0)
        if self.alpha > 0.985:
            self.alpha = 1.0   # fully opaque blits take SDL's fast path (a fade costs ~4x)
        self.spin = (self.spin + self.SPIN * dt) % 360.0

    def covers(self, x, y):
        return self.alpha > 0.1 and math.hypot(x - self.x, y - self.y) < self.outer + 12 * self.u

    # ------------------------------------------------------------------ drawing
    def _make_disc(self, icon):
        s = pygame.Surface((self.S, self.S), pygame.SRCALPHA)
        c = self.S / 2
        accent = ACCENT.get(icon, ACCENT[None])
        lw = max(2, int(round(2.5 * self.u)))
        pygame.draw.circle(s, (0, 0, 0, 215), (c, c), self.outer + lw)
        pygame.draw.circle(s, accent, (c, c), self.outer, lw)
        pygame.draw.circle(s, accent, (c, c), self.R, lw)
        return s

    def _make_ring(self, items):
        s = pygame.Surface((self.S, self.S), pygame.SRCALPHA)
        c = self.S / 2
        rt = self.R + self.band * 0.5
        circ = math.tau * rt
        size = int(self.band * 0.8)
        while True:
            font = font_of(size)
            one = SEP.join(items) + SEP
            w1 = sum(font.size(ch)[0] for ch in one)
            reps = max(1, min(3, int(circ * 0.98 // w1)))  # short text goes round twice, not spaced out
            txt = one * reps
            width = w1 * reps
            if width <= circ * 0.98:
                break
            if size > self.band * 0.55:
                size = max(int(self.band * 0.55), int(size * circ * 0.97 / width))
            elif len(items) > 2:
                items = items[:-1]
            else:
                break
        extra = max(0.0, (circ - width) / len(txt))
        probe = font.render("H", True, TEXT)
        lift = probe.get_height() / 2 - probe.get_bounding_rect().centery  # caps sit above the middle
        pos = 0.0
        for ch in txt:
            adv = font.size(ch)[0] + extra
            if ch != " ":
                phi = math.pi / 2 - (pos + adv / 2) / rt   # from the bottom, anticlockwise
                g = pygame.transform.rotozoom(font.render(ch, True, TEXT), 90 - math.degrees(phi), 1.0)
                r = rt + lift
                s.blit(g, g.get_rect(center=(c + math.cos(phi) * r, c + math.sin(phi) * r)))
            pos += adv
        return s

    def _make_center(self, report, clock):
        d = int(2 * self.R)
        s = pygame.Surface((d, d), pygame.SRCALPHA)
        r = self.R
        if report and report.get("temp") is not None:
            draw_icon(s, report.get("icon"), r, r * 0.6, r * 0.42)
            font = font_of(int(r * 0.7))
            num = font.render(f"{round(report['temp'])}", True, TEXT)
            deg = font.render("\u00b0", True, TEXT)
            tw = num.get_width() + int(deg.get_width() * 0.55)
            x0 = r - tw / 2
            rect = num.get_rect(midleft=(x0, r * 1.36))
            s.blit(num, rect)
            s.blit(deg, deg.get_rect(midleft=(rect.right - deg.get_width() * 0.3, rect.centery)))
        else:
            t = font_of(int(r * 0.62)).render(clock, True, TEXT)
            s.blit(t, t.get_rect(center=(r, r)))
        return s

    def draw(self, surf, report, wall):
        if self.alpha < 0.02:
            return
        icon = report.get("icon") if report else None
        if self.t - self._clock_ok[1] > 30:
            self._clock_ok = (clock_trusted(), self.t)
        ok = self._clock_ok[0]
        items = tuple(ring_items(report, wall, ok))
        if self._ring_key != (icon, items):
            # The disc is round, so it turns with the text: one image, one rotation, one blit
            ring = self._make_disc(icon)
            ring.blit(self._make_ring(list(items)), (0, 0))
            self._ring, self._ring_key = ring, (icon, items)
            self._ring_rot = (None, None)
        clock = clock_text(report, wall, ok)
        ckey = (icon, report.get("temp") if report else None, None if report else clock)
        if self._center_key != ckey:
            self._center, self._center_key = self._make_center(report, clock), ckey
            self._center_rot = (None, None)
        q = int(self.spin) % 360
        if self._ring_rot[0] != q:
            self._ring_rot = (q, _fast(pygame.transform.rotozoom(self._ring, -q, 1.0)))  # clockwise
        f = int(round(self.face / 3.0) * 3) % 360
        if self._center_rot[0] is None or (self._center_rot[0] != f and self.t - self._center_at > 0.12):
            self._center_rot = (f, _fast(pygame.transform.rotozoom(self._center, f, 1.0)))
            self._center_at = self.t
        cx = self.x + 4 * self.u * math.sin(self.t * 0.8)
        cy = self.y + 6 * self.u * math.sin(self.t * 0.63 + 1.0)
        a = int(255 * min(1.0, self.alpha))
        for img in (self._ring_rot[1], self._center_rot[1]):
            img.set_alpha(a)
            surf.blit(img, img.get_rect(center=(cx, cy)))
