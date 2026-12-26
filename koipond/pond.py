"""The pond scene: water, koi, ripples and lily pads."""
from __future__ import annotations

import colorsys
import math
import random

import pygame

from .koi import BLACK, Koi, mix
from .scenes.common import Scene

WATER = (16, 52, 66)        # water colour at brightness 1.0 (fins and deep fish blend toward it)
RING = (196, 232, 240)      # ripple highlight


# ---------------------------------------------------------------------------- background
def _smooth_noise(w, h, cells, nprng):
    """Smooth value noise in [0, 1] (bilinear with smoothstep), shape (h, w)."""
    import numpy as np

    gw = cells + 1
    gh = max(2, int(round(cells * h / w)) + 1)
    grid = nprng.random((gh, gw)).astype(np.float32)
    fx = np.linspace(0, gw - 1, w, dtype=np.float32)
    fy = np.linspace(0, gh - 1, h, dtype=np.float32)
    ix = np.minimum(fx.astype(int), gw - 2)
    iy = np.minimum(fy.astype(int), gh - 2)
    tx, ty = fx - ix, fy - iy
    tx = tx * tx * (3 - 2 * tx)
    ty = (ty * ty * (3 - 2 * ty))[:, None]
    top = grid[iy][:, ix] * (1 - tx) + grid[iy][:, ix + 1] * tx
    bot = grid[iy + 1][:, ix] * (1 - tx) + grid[iy + 1][:, ix + 1] * tx
    return top * (1 - ty) + bot * ty


def _box_blur(a, r):
    """Separable box blur of radius r on a 2-D float array."""
    import numpy as np

    k = 2 * r + 1
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (r + 1, r)
        c = np.cumsum(np.pad(a, pad, mode="edge"), axis=axis, dtype=np.float32)
        a = (np.take(c, range(k, c.shape[axis]), axis=axis) -
             np.take(c, range(0, c.shape[axis] - k), axis=axis)) / k
    return a


def make_background(w, h, style, rng, brightness=1.0):
    """Pre-render the pond floor once. Returns (surface, water reference colour)."""
    surf = pygame.Surface((w, h))
    if style == "dark":
        surf.fill((0, 0, 0))
        return surf, (0, 0, 0)

    import numpy as np

    nprng = np.random.default_rng(rng.randrange(1 << 30))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    d = np.sqrt(((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2)
    t = np.clip(d / 1.25, 0.0, 1.0)[..., None]
    centre = np.array([22, 68, 80], np.float32)
    edge = np.array([6, 26, 36], np.float32)
    img = centre * (1 - t) + edge * t

    # Large soft mottling (silt, algae, light) - two octaves of smooth noise.
    mottle = 0.65 * _smooth_noise(w, h, 9, nprng) + 0.35 * _smooth_noise(w, h, 22, nprng)
    img *= (0.78 + 0.44 * mottle)[..., None]
    img[..., 1] += (mottle - 0.5) * 8  # a little greener where it's lighter

    # Pebbles: drawn at half size, then blurred, so they read as stones under water.
    pw, ph = w // 2, h // 2
    peb = pygame.Surface((pw, ph))
    peb.fill((128, 128, 128))
    density = _smooth_noise(pw, ph, 6, nprng)
    for _ in range(int(pw * ph / 55)):
        x, y = rng.randrange(pw), rng.randrange(ph)
        if rng.random() > density[y, x] * 1.4:
            continue
        rx, ry = rng.uniform(1.5, 4.5), rng.uniform(1.2, 3.2)
        v = rng.randint(96, 150)
        pygame.draw.ellipse(peb, (v + 6, v + 4, v - 4), (x, y, rx * 2, ry * 2))
        pygame.draw.ellipse(peb, (v + 22, v + 22, v + 16), (x + rx * 0.3, y + ry * 0.2, rx, ry))
    tex = pygame.surfarray.array3d(peb).transpose(1, 0, 2).astype(np.float32)[..., 0]
    tex = _box_blur(_box_blur(tex, 1), 1)
    tex = np.repeat(np.repeat(tex, 2, axis=0), 2, axis=1)
    tex = _box_blur(tex, 1)
    th, tw = tex.shape
    full = np.full((h, w), 128.0, np.float32)
    full[:th, :tw] = tex
    img += ((full - 128.0) * 0.30)[..., None]
    img *= float(brightness)

    # Fade to black at the very edge so the projection has no hard rectangle.
    edge_px = 0.07 * min(w, h)
    ex = np.minimum(xx, w - 1 - xx)
    ey = np.minimum(yy, h - 1 - yy)
    f = np.clip(np.minimum(ex, ey) / edge_px, 0.0, 1.0)
    f = (f * f * (3 - 2 * f))[..., None]
    img *= f

    arr = np.clip(img, 0, 255).astype(np.uint8).transpose(1, 0, 2)
    pygame.surfarray.blit_array(surf, np.ascontiguousarray(arr))
    return surf, tuple(int(c * brightness) for c in WATER)


# ---------------------------------------------------------------------------- ripples
def rainbow(h):
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, 0.55, 1.0)
    return (int(r * 255), int(g * 255), int(b * 255))


class Ripple:
    __slots__ = ("x", "y", "r", "speed", "age", "life", "strength", "base", "width", "spacing", "ring")

    def __init__(self, x, y, strength, base, gain=1.0, unit=1.0, width=2, spacing=13.0, ring=RING):
        self.x, self.y = x, y
        self.strength = strength * gain
        self.r = 2.0
        self.speed = (55 + 75 * math.sqrt(strength)) * unit
        self.width = width
        self.spacing = spacing
        self.age = 0.0
        self.life = 1.4 + 1.6 * strength
        self.base = base
        self.ring = ring

    def update(self, dt):
        self.age += dt
        self.r += self.speed * dt
        self.speed *= max(0.0, 1.0 - dt * 0.35)
        return self.age < self.life

    def draw(self, surf):
        fade = (1.0 - self.age / self.life)
        a0 = self.strength * fade * math.sqrt(fade)
        rings = 3 if self.strength > 0.45 else 2
        for k in range(rings):
            rr = self.r - k * self.spacing
            if rr < 2:
                break
            a = a0 * (1.0 - k * 0.32)
            if a < 0.04:
                continue
            w = self.width if a > 0.3 else max(1, self.width - 1)
            pygame.draw.circle(surf, mix(self.base, self.ring, min(1.0, a)), (self.x, self.y), rr, w)


# ---------------------------------------------------------------------------- lily pads
def make_pad_sprite(radius, rng, lotus, vivid=False):
    size = int(radius * 2 + 6)
    c = size / 2
    pad = pygame.Surface((size, size), pygame.SRCALPHA)
    if vivid:  # a light yellow-green with a pale rim reads on a brown floor; a dark green doesn't
        green = (rng.randint(110, 140), rng.randint(190, 215), rng.randint(70, 95))
        pygame.draw.circle(pad, mix(green, (255, 255, 255), 0.5), (c, c), radius)
        pygame.draw.circle(pad, green, (c, c), radius - max(2, radius / 12))
    else:
        green = (rng.randint(46, 66), rng.randint(110, 136), rng.randint(46, 62))
        pygame.draw.circle(pad, mix(green, (0, 0, 0), 0.25), (c, c), radius)
        pygame.draw.circle(pad, green, (c, c), radius - 2)
    # Veins
    vein = mix(green, (0, 0, 0), 0.18)
    for k in range(9):
        a = 0.35 + k * (math.tau - 0.7) / 8
        pygame.draw.line(pad, vein, (c, c), (c + math.cos(a) * radius * 0.9, c + math.sin(a) * radius * 0.9), 1)
    pygame.draw.circle(pad, mix(green, (255, 255, 255), 0.18), (c - radius * 0.25, c - radius * 0.3), radius * 0.35, 2)
    # Notch (a wedge cut to the centre)
    notch = [(c, c), (c + radius + 4, c - radius * 0.22), (c + radius + 4, c + radius * 0.22)]
    pygame.draw.polygon(pad, (0, 0, 0, 0), notch)
    if lotus:
        fx, fy = c - radius * 0.2, c + radius * 0.15
        pink = (246, rng.randint(150, 180), rng.randint(190, 210))
        for k in range(8):
            a = k * math.tau / 8
            px, py = fx + math.cos(a) * radius * 0.22, fy + math.sin(a) * radius * 0.22
            pygame.draw.circle(pad, mix(pink, (255, 255, 255), 0.15 if k % 2 else 0.0), (px, py), radius * 0.17)
        pygame.draw.circle(pad, (250, 214, 96), (fx, fy), radius * 0.11)
    shadow = pad.copy()
    shadow.fill((0, 0, 0, 255), special_flags=pygame.BLEND_RGBA_MIN)
    shadow.fill((255, 255, 255, 80), special_flags=pygame.BLEND_RGBA_MIN)
    return pad, shadow


class LilyPad:
    def __init__(self, x, y, radius, rng, lotus, vivid=False):
        self.x, self.y, self.radius = x, y, radius
        self.vx = rng.uniform(-3, 3)
        self.vy = rng.uniform(-3, 3)
        self.angle = rng.uniform(0, 360)
        self.spin = rng.uniform(-2.0, 2.0)
        self.sprite, self.shadow = make_pad_sprite(radius, rng, lotus, vivid)
        self._cache_angle = None
        self._rot = self._rot_shadow = None

    def push(self, sx, sy, amount):
        dx, dy = self.x - sx, self.y - sy
        d = math.hypot(dx, dy) or 1.0
        self.vx += dx / d * amount
        self.vy += dy / d * amount
        self.spin += amount * 0.15 * (1 if dx * dy > 0 else -1)

    def update(self, dt, w, h, rng):
        self.vx += rng.gauss(0, 1) * dt * 1.5
        self.vy += rng.gauss(0, 1) * dt * 1.5
        damp = max(0.0, 1.0 - dt * 0.4)
        self.vx *= damp
        self.vy *= damp
        self.spin *= max(0.0, 1.0 - dt * 0.2)
        self.x += self.vx * dt
        self.y += self.vy * dt
        self.angle = (self.angle + self.spin * dt) % 360
        m = self.radius + 0.05 * min(w, h)
        if self.x < m:
            self.vx += (m - self.x) * dt * 2
        if self.x > w - m:
            self.vx -= (self.x - (w - m)) * dt * 2
        if self.y < m:
            self.vy += (m - self.y) * dt * 2
        if self.y > h - m:
            self.vy -= (self.y - (h - m)) * dt * 2

    def speed(self):
        return math.hypot(self.vx, self.vy)

    def draw_shadow(self, surf):
        self._rotate()
        r = self._rot_shadow.get_rect(center=(self.x + 6, self.y + 8))
        surf.blit(self._rot_shadow, r)

    def draw(self, surf):
        self._rotate()
        surf.blit(self._rot, self._rot.get_rect(center=(self.x, self.y)))

    def _rotate(self):
        if self._cache_angle is None or abs(self.angle - self._cache_angle) > 1.5:
            self._rot = _screen_format(pygame.transform.rotozoom(self.sprite, self.angle, 1.0))
            self._rot_shadow = _screen_format(pygame.transform.rotozoom(self.shadow, self.angle, 1.0))
            self._cache_angle = self.angle


def _screen_format(img):
    """rotozoom's output isn't in the screen's pixel format, which makes each blit several times
    slower; these are drawn every frame until they turn again."""
    try:
        return img.convert_alpha()
    except pygame.error:     # (no display yet: tests)
        return img


# ---------------------------------------------------------------------------- the pond
class Pond(Scene):
    name = "koi"
    title = "Koi pond"
    MAX_RIPPLES = 40
    MAX_PELLETS = 30
    PELLET_LIFE = 20.0

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        pc, bc = cfg["pond"], cfg["behaviour"]
        self.rng = random.Random(seed)
        self.style = pc["style"]
        self.bg, self.water = make_background(self.w, self.h, self.style, self.rng,
                                              float(pc["background_brightness"]))
        self.shadows = self.style != "dark"
        self.margin = 0.08 * min(self.w, self.h)
        # Distances in the config are for a 960x540 picture: scale them to this one
        self.scare_radius = float(bc["scare_radius"]) * self.unit
        self.calm_seconds = float(bc["calm_seconds"])
        self.footstep = float(bc["footstep_spacing"]) * self.unit
        self.curiosity = float(bc["curiosity"])
        self.flock_seconds = float(bc["flock_seconds"])
        self.attract_range = 1.5 * max(self.w, self.h)  # koi come from anywhere in the pond
        self.threats = []
        self.calm_spots = []
        self.ripples = []
        self.pellets = []     # [x, y, age] fish food from a left click
        self.swirls = []      # [x, y, strength, radius] whirlpools from the mouse wheel
        self.rain = 0.0       # seconds of rain left (keyboard mashing)
        self.hue = 0.0
        pp = cfg["people"]
        self.kid_calm = float(pp["kid_calm_seconds"])
        self.kid_flock = float(pp["kid_flock_seconds"])
        self.adult_scale = float(pp["adult_fish_size"])
        # Running totals, read by the data logger
        self.counters = {"ripples": 0, "splashes": 0, "footsteps": 0, "gulps": 0, "food": 0, "eaten": 0,
                         "swirls": 0, "rain": 0, "big_koi": 0}

        unit = min(self.w, self.h) / 540.0  # sizes are tuned for a 960x540 canvas
        rng = self.rng
        self.fish = []
        for _ in range(int(pc["fish"])):
            length = rng.uniform(95, 165) * unit * float(pc["fish_size"])
            self.fish.append(Koi(rng.uniform(0.2, 0.8) * self.w, rng.uniform(0.2, 0.8) * self.h, length, rng))
        self.minimal = cfg["display"]["backdrop"] == "minimal"
        self.ls = float(cfg["display"]["line_scale"])
        self._fish_brightness = float(pc["fish_brightness"])
        self._fish_size = float(pc["fish_size"])
        self._rim = max(1.5, 1.3 * self.unit * self.ls) if cfg["display"]["outline"] else 0.0
        for f in self.fish:
            self._dress(f)
        self.pads = []
        for i in range(int(pc["lily_pads"])):
            r = rng.uniform(24, 46) * unit
            self.pads.append(LilyPad(rng.uniform(0.12, 0.88) * self.w, rng.uniform(0.12, 0.88) * self.h,
                                     r, rng, lotus=bool(pc["lotus"]) and i % 3 == 0, vivid=bool(self._rim)))

    # -- scene interface ---------------------------------------------------------
    def poke(self, x, y):
        self.add_ripple(x, y, 0.8)

    def press(self, x, y, button):
        if button == 1:     # sprinkle food: the koi race over to eat it
            u = self.unit
            for _ in range(self.rng.randint(4, 6)):
                if len(self.pellets) >= self.MAX_PELLETS:
                    self.pellets.pop(0)
                a, d = self.rng.uniform(0, math.tau), self.rng.uniform(0, 18 * u)
                self.pellets.append([x + math.cos(a) * d, y + math.sin(a) * d, 0.0])
            self.add_ripple(x, y, 0.3, scare=False, gulp=False)
            self.counters["food"] += 1
        elif button == 3:   # a big splash
            self.add_ripple(x, y, 1.0)
            self.counters["splashes"] += 1
        else:
            self.poke(x, y)

    def scroll(self, x, y, dy):
        """Stir the water: the koi and lily pads swirl round the pointer."""
        u = self.unit
        for s in self.swirls:
            if math.hypot(s[0] - x, s[1] - y) < 120 * u:
                s[0], s[1] = x, y
                s[2] = max(-3.0, min(3.0, s[2] + 0.45 * dy))
                break
        else:
            self.swirls.append([x, y, max(-3.0, min(3.0, 0.45 * dy)), 260 * u])
            self.swirls = self.swirls[-3:]
        self.counters["swirls"] += 1

    def splash(self, x, y, strength=0.6):
        self.hue = (self.hue + 0.13) % 1.0
        self.add_ripple(x, y, strength * 0.9, ring=rainbow(self.hue))

    def hear(self, kind, value):
        """Singing makes coloured ripples across the water: the note picks the colour and where
        across the pond, the loudness how big."""
        if kind != "voice":
            return super().hear(kind, value)
        from .scenes.common import pitch_place
        hz, loud = value
        k = pitch_place(hz)
        x = self.w * (0.15 + 0.7 * k) + self.rng.uniform(-40, 40) * self.unit
        y = self.h * self.rng.uniform(0.25, 0.75)
        self.add_ripple(x, y, 0.25 + 0.4 * loud, scare=False, ring=rainbow(0.85 * k), gulp=False)
        self.counters["sung"] = self.counters.get("sung", 0) + 1

    def mash(self):
        self.rain = 2.5     # a rain shower
        self.counters["rain"] += 1

    def gauges(self):
        n = max(1, len(self.fish))
        return {"feeding": sum(1 for f in self.fish if f.feeding),
                "fear": round(sum(f.fear for f in self.fish) / n, 3), "ripples": len(self.ripples),
                "big_koi": sum(1 for f in self.fish if f.scale > 1.1), "pellets": len(self.pellets)}

    def state(self):
        return {"fish": [{"variety": f.variety, "x": round(f.x), "y": round(f.y), "heading": round(f.heading, 2),
                          "speed": round(f.speed, 1), "fear": round(f.fear, 2), "depth": round(f.depth, 2),
                          "feeding": f.feeding} for f in self.fish],
                "ripples": len(self.ripples), "pads": [[round(p.x), round(p.y)] for p in self.pads],
                "pellets": len(self.pellets), "swirls": [[round(s[0]), round(s[1]), round(s[2], 2)] for s in self.swirls]}

    # -- events -----------------------------------------------------------------
    def bg_color_at(self, x, y):
        xi = int(min(self.w - 1, max(0, x)))
        yi = int(min(self.h - 1, max(0, y)))
        c = self.bg.get_at((xi, yi))
        return (c[0], c[1], c[2])

    def add_ripple(self, x, y, strength, scare=True, ring=RING, gulp=None):
        if len(self.ripples) >= self.MAX_RIPPLES:
            self.ripples.pop(0)
        gain = (1.0 if self.shadows else 1.5) * (1.0 + 0.3 * (self.ls - 1.0))
        self.ripples.append(Ripple(x, y, strength, self.bg_color_at(x, y), gain, self.unit,
                                   max(1, int(round(2 * self.unit * self.ls))),
                                   13 * self.unit * max(1.0, self.ls ** 0.5), ring))
        self.counters["ripples"] += 1
        if (not scare) if gulp is None else gulp:
            self.counters["gulps"] += 1
        if scare:
            radius = self.scare_radius * (0.5 + 0.6 * strength)
            for f in self.fish:
                d = math.hypot(f.x - x, f.y - y)
                if d < radius:
                    f.scare(x, y, strength * (1.0 - d / radius))
            for p in self.pads:
                d = math.hypot(p.x - x, p.y - y)
                if d < radius:
                    p.push(x, y, 25 * strength * (1.0 - d / radius))

    def self_motion_near(self, x, y):
        """True if (x, y) is somewhere our own projection is changing (fish, ripples, drifting pads)."""
        for f in self.fish:
            bx, by = f.body_point()
            if (bx - x) ** 2 + (by - y) ** 2 < (f.length * 0.75) ** 2:
                return True
        for r in self.ripples:
            d = math.hypot(r.x - x, r.y - y)
            if abs(d - r.r) < 35 + r.speed * 0.3 or d < 30:
                return True
        for p in self.pads:
            if p.speed() > 8 and (p.x - x) ** 2 + (p.y - y) ** 2 < (p.radius * 1.4) ** 2:
                return True
        return False

    def _dress(self, f):
        """The floor's look for a koi: brightness, light rim, and no black on a dark pond."""
        if self.style == "dark":
            # A projector can't show black: lift black koi to charcoal so they stay visible.
            lift = (74, 74, 80)
            f.base = lift if f.base == BLACK else f.base
            f.patches = [(t, o, r, lift if c == BLACK else c) for (t, o, r, c) in f.patches]
        f.brightness = self._fish_brightness
        f.rim = self._rim
        return f

    # -- simulation ---------------------------------------------------------------
    def update(self, dt, people, now):
        self.now = now
        if not hasattr(self, "base_count"):
            self.base_count = len(self.fish)
            self.extra_until = now
        target = self.base_count + int(6 * getattr(self, "level", 0))
        if len(self.fish) < target:
            # (sound-reactive visitors: dressed for the floor like the rest, so they don't stand out)
            length = self.rng.uniform(95, 165) * self.unit * self._fish_size
            self.fish.append(self._dress(Koi(-20, self.rng.uniform(0, self.h), length, self.rng)))
            self.extra_until = now + 4
        elif len(self.fish) > target and now > self.extra_until:
            self.fish.pop()
            self.extra_until = now + .5
        threats, calm, calm_people = [], [], []
        u = self.unit
        for p in people:
            speed = math.hypot(p.vx, p.vy)
            if p.is_new:
                self.add_ripple(p.x, p.y, 0.9)
                self.counters["splashes"] += 1
                p.is_new = False
            kid = p.kind == "kid"
            calm_s = self.kid_calm if kid else self.calm_seconds   # kids can't stand still for long
            flock_s = self.kid_flock if kid else self.flock_seconds
            if now - p.still_since >= calm_s:
                # Bold koi come at calm_seconds; by calm_seconds + flock_seconds every koi has come
                still = now - p.still_since - calm_s
                level = self.curiosity + (1.0 - self.curiosity) * min(1.0, still / max(0.1, flock_s))
                calm.append((p.x, p.y, p.r + 45 * u, level, p.kind))
                calm_people.append(p)
                threats.append((p.x, p.y, p.r + 20 * u, 0.6))  # don't swim into feet
            else:
                s = min(1.0, 0.3 + speed / (240.0 * u))
                # Bias flight away from the next footfall, with a cap for noisy detections.
                lead = min(.075, 38*u/max(speed, 1.))
                threats.append((p.x + lead*p.vx, p.y + lead*p.vy, p.r + self.scare_radius * (0.5 + 0.6 * s), s))
            if p.travel >= self.footstep:
                p.travel = 0.0
                ring = RING
                if kid:  # kids leave rainbow footprints
                    self.hue = (self.hue + 0.11) % 1.0
                    ring = rainbow(self.hue)
                self.add_ripple(p.x + self.rng.uniform(-6, 6), p.y + self.rng.uniform(-6, 6), 0.55, ring=ring)
                self.counters["footsteps"] += 1
        # Food: every koi comes, and eats what it reaches
        for pel in self.pellets:
            pel[2] += dt
            calm.append((pel[0], pel[1], 6 * u, 1.0, "food"))
        self.threats, self.calm_spots = threats, calm

        # Grown-ups get the big koi: each fish grows toward the size that suits whoever is nearest
        humans = [p for p in people if p.kind in ("adult", "kid") or p.cls in (0, -1)]
        for f in self.fish:
            target = 1.0
            if humans:
                near = min(humans, key=lambda p: (p.x - f.x) ** 2 + (p.y - f.y) ** 2)
                if near.kind == "adult":
                    target = self.adult_scale
            elif self.audience == "adult":
                target = self.adult_scale
            if target > 1.0 and f.scale_target <= 1.0:
                self.counters["big_koi"] += 1
            f.scale_target = target

        for s in self.swirls:
            s[2] *= max(0.0, 1.0 - dt * 0.45)
        self.swirls = [s for s in self.swirls if abs(s[2]) > 0.05]
        if self.rain > 0:
            self.rain -= dt
            for _ in range(int(16 * dt) + (1 if self.rng.random() < (16 * dt) % 1 else 0)):
                self.add_ripple(self.rng.uniform(0.05, 0.95) * self.w, self.rng.uniform(0.05, 0.95) * self.h,
                                self.rng.uniform(0.15, 0.3), scare=False, gulp=False)

        for f in self.fish:
            f.update(dt, self)
        if self.pellets:
            keep = []
            for pel in self.pellets:
                eater = None
                for f in self.fish:
                    if (f.x - pel[0]) ** 2 + (f.y - pel[1]) ** 2 < (0.16 * f.length + 5 * u) ** 2:
                        eater = f
                        break
                if eater:
                    self.add_ripple(pel[0], pel[1], 0.3, scare=False)
                    self.counters["eaten"] += 1
                elif pel[2] < self.PELLET_LIFE:
                    keep.append(pel)
            self.pellets = keep
        # Visitor stats: time spent still, and how many koi came to them
        for p in calm_people:
            p.calm_time += dt
            ring = (p.r + 45 * u) * 1.7
            n = sum(1 for f in self.fish if f.feeding and (f.x - p.x) ** 2 + (f.y - p.y) ** 2 < ring * ring)
            if n > p.max_feeding:
                p.max_feeding = n
        self.ripples = [r for r in self.ripples if r.update(dt)]
        for p in self.pads:
            for sx, sy, s, rad in self.swirls:
                ox, oy = p.x - sx, p.y - sy
                d = math.hypot(ox, oy)
                if 1.0 < d < rad:
                    w = (1.0 - d / rad) * s
                    p.vx += -oy / d * w * 30 * u * dt
                    p.vy += ox / d * w * 30 * u * dt
                    p.spin += w * 20 * dt
            p.update(dt, self.w, self.h, self.rng)

    def draw(self, surf):
        surf.blit(self.bg, (0, 0))
        fish = sorted(self.fish, key=lambda f: -f.depth)  # deepest first
        for f in fish:
            f.prepare()
        if self.shadows and not self.minimal:  # a shadow can't show on an unlit floor
            for f in fish:
                # Shadow = the local water colour, darkened (a fixed colour glows near the dark edges)
                bx, by = f.body_point()
                f.draw_shadow(surf, mix(self.bg_color_at(bx, by), (0, 0, 0), 0.6))
        for f in fish:
            f.draw(surf, self.water, self.aa)
        for r in self.ripples:
            r.draw(surf)
        u = self.unit
        for sx, sy, s, _ in self.swirls:  # the whirlpool: arcs turning with the current
            a = min(1.0, abs(s) / 1.5)
            col = mix(self.bg_color_at(sx, sy), (170, 225, 245), 0.25 + 0.6 * a)
            spin = self.now * 2.2 * s
            for k, rr in enumerate((38 * u, 70 * u, 104 * u)):
                rect = pygame.Rect(0, 0, rr * 2, rr * 2)
                rect.center = (sx, sy)
                start = spin * (1.0 - 0.25 * k) + k * 2.1
                for j in range(2):
                    a0 = start + j * math.pi
                    pygame.draw.arc(surf, col, rect, a0, a0 + 1.4, max(1, int(round(2 * u * self.ls))))
        if self.shadows and not self.minimal:
            for p in self.pads:
                p.draw_shadow(surf)
        for p in self.pads:
            p.draw(surf)
        for x, y, age in self.pellets:  # food floats on top
            r = 3.4 * u * (1.0 if age < self.PELLET_LIFE - 3 else max(0.3, (self.PELLET_LIFE - age) / 3))
            if self.outline:
                pygame.draw.circle(surf, (255, 255, 240), (x, y), r + max(1.0, 1.2 * u))
            pygame.draw.circle(surf, (236, 170, 90), (x, y), r)
