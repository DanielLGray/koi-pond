"""Keyboard and mouse, made for small hands.

Keyboard: with `input.kid_proof` (the default) every key is a toy. The keyboard is mapped onto
the floor (Q at the top left, M at the bottom, the space bar along the bottom edge), so each key
splashes where it sits. Mashing lots of keys at once sets off something bigger, but nothing can
switch scenes, quit, or pile up effects without limit. Grown-ups hold Esc on its own for 3 seconds
to open a menu (scenes, mode, debug, quit). Mashing closes it again.

Mouse: the pointer takes part like a person standing on the floor (koi come to it when it stays
still, cars steer round it, it pops bubbles), and the buttons and wheel do something in each
scene. Hold the middle button (the wheel) for a moment to go to the next scene.
"""
from __future__ import annotations

import math
from collections import deque

from .people import POINTER
from .tracker import Person
from .ui import render, text

ESC = 41  # SDL scancode


def _spots():
    """SDL scancode -> (u, v) on the floor, laid out like a keyboard."""
    code = {c: 4 + ord(c) - ord("a") for c in "abcdefghijklmnopqrstuvwxyz"}
    code.update({str(d): 29 + d for d in range(1, 10)})
    code.update({"0": 39, "-": 45, "=": 46, "[": 47, "]": 48, "\\": 49, ";": 51, "'": 52, "`": 53,
                 ",": 54, ".": 55, "/": 56})
    spots = {}
    for chars, stagger, v in (("`1234567890-=", 0.0, 0.24), ("qwertyuiop[]\\", 0.55, 0.43),
                              ("asdfghjkl;'", 0.8, 0.62), ("zxcvbnm,./", 1.3, 0.81)):
        for i, c in enumerate(chars):
            spots[code[c]] = ((i + stagger + 0.5) / 13.6, v)
    for i in range(12):  # F1..F12
        spots[58 + i] = ((i + 1.5) / 13.6, 0.06)
    spots.update({44: (0.5, 0.95), 40: (0.93, 0.62), 42: (0.95, 0.24), 43: (0.03, 0.43), 57: (0.03, 0.62),
                  ESC: (0.03, 0.06), 225: (0.05, 0.81), 229: (0.92, 0.81), 224: (0.04, 0.95), 228: (0.96, 0.95),
                  226: (0.2, 0.95), 230: (0.8, 0.95), 227: (0.12, 0.95), 231: (0.88, 0.95),
                  79: (0.97, 0.9), 80: (0.89, 0.9), 81: (0.93, 0.95), 82: (0.93, 0.85)})
    return spots


SPOTS = _spots()


def input_device_names(path="/proc/bus/input/devices"):
    """The names of the keyboards, mice and other input devices the kernel knows about now (a
    Bluetooth mouse drops off this list when it sleeps or loses its connection)."""
    try:
        with open(path, errors="replace") as f:
            text = f.read()
    except OSError:
        return []
    return sorted({ln.split("=", 1)[1].strip().strip('"') for ln in text.splitlines() if ln.startswith("N: Name=")})


class RateLimit:
    """Token bucket: at most `rate` per second, bursts of `burst`."""

    def __init__(self, rate, burst=None):
        self.rate = float(rate)
        self.burst = float(burst if burst is not None else max(1.0, rate * 1.5))
        self.tokens = self.burst
        self.t = None

    def take(self, now):
        if self.t is not None:
            self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)
        self.t = now
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False


def new_stats():
    return {"keys": 0, "key_effects": 0, "keys_dropped": 0, "mashes": 0, "clicks": 0, "clicks_dropped": 0,
            "right_clicks": 0, "middle_clicks": 0, "scrolls": 0, "mouse_px": 0, "admin_opens": 0}


class Toast:
    """A short message on the floor (mode changes, teaching, the admin menu's actions)."""

    def __init__(self):
        self.msg = ""
        self.left = 0.0
        self.total = 1.0
        self.box = None     # where it was last drawn (so the motion detector can ignore it)

    def show(self, msg, seconds=3.0):
        self.msg, self.left, self.total = msg, seconds, seconds

    def tick(self, dt):
        self.left = max(0.0, self.left - dt)

    def draw(self, surf, unit):
        if self.left <= 0 or not self.msg:
            self.box = None
            return
        import pygame

        a = min(1.0, self.left / 0.4, (self.total - self.left) / 0.2 + 0.2)
        size = int(30 * unit)
        img = render(self.msg, size, (255, 244, 214))
        w, h = surf.get_size()
        box = img.get_rect(center=(w // 2, int(h - 46 * unit))).inflate(int(28 * unit), int(14 * unit))
        self.box = box
        panel = pygame.Surface(box.size, pygame.SRCALPHA)
        panel.fill((0, 0, 0, int(200 * a)))
        pygame.draw.rect(panel, (255, 244, 214, int(255 * a)), panel.get_rect(), max(1, int(2 * unit)),
                         border_radius=int(8 * unit))
        surf.blit(panel, box)
        img = img.copy()
        img.set_alpha(int(255 * a))
        surf.blit(img, img.get_rect(center=box.center))


class AdminMenu:
    @staticmethod
    def _scene_lines():
        from .scenes import SCENES

        keys = [f"{(i + 1) % 10} {name}" for i, name in enumerate(SCENES[:10])]
        lines = ["  ".join(keys[:5]), "  ".join(keys[5:])]
        if len(SCENES) > 10:
            lines += ["N  next scene (and " + ", ".join(SCENES[10:]) + ")", "T  floor test"]
        else:
            lines += ["T  floor test     N  next scene"]
        return tuple(lines)

    LINES = _scene_lines.__func__() + (
        "M  mode: auto / kid / grown-up", "L  lights: no night hours tonight / back on",
        "C  calm mode on / off     K  square up the picture",
        "D  debug overlay     S  snapshot",
        "Q  quit (the service restarts it)", "Esc  close")
    TIMEOUT = 20.0

    def __init__(self):
        self.open = False
        self.since = 0.0
        self.box = None

    def draw(self, surf, unit, mode):
        import pygame

        w, h = surf.get_size()
        size = int(26 * unit)
        lines = [f"Grown-up menu  (mode: {mode})"] + list(self.LINES)
        imgs = [render(t, size if i else int(size * 1.15), (255, 236, 170) if i == 0 else (235, 240, 245))
                for i, t in enumerate(lines)]
        bw = max(i.get_width() for i in imgs) + int(40 * unit)
        bh = sum(i.get_height() + int(8 * unit) for i in imgs) + int(30 * unit)
        box = pygame.Rect(0, 0, bw, bh)
        box.center = (w // 2, h // 2)
        self.box = box
        panel = pygame.Surface(box.size, pygame.SRCALPHA)
        panel.fill((0, 0, 0, 225))
        pygame.draw.rect(panel, (255, 236, 170), panel.get_rect(), max(2, int(3 * unit)), border_radius=int(12 * unit))
        surf.blit(panel, box)
        y = box.top + int(15 * unit)
        for img in imgs:
            surf.blit(img, (box.left + int(20 * unit), y))
            y += img.get_height() + int(8 * unit)


class Keyboard:
    """Turns key presses into actions for the app: ("splash", x, y, strength), ("mash",), or
    grown-up commands from the menu (or directly, if kid_proof is off)."""

    MASH_KEYS = 7        # this many presses within MASH_WINDOW...
    MASH_WINDOW = 0.7
    MASH_HELD = 5        # ...or this many keys held down at once
    MASH_COOLDOWN = 3.0
    MASH_END = 2.5       # a mash "session" ends after this long without a key
    ESC_HOLD = 3.0
    STUCK = 8.0          # a key "held" longer than this is assumed released (lost key-up)
    # the keys squaring up the picture uses (USB scancodes): arrows, 1-4, R, Enter, keypad Enter, Esc
    KEYSTONE_KEYS = frozenset((79, 80, 81, 82, 30, 31, 32, 33, 21, 40, 88, 41))

    def __init__(self, size, ic, stats, rng):
        self.w, self.h = size
        self.kid_proof = bool(ic["kid_proof"])
        self.bucket = RateLimit(float(ic["effects_per_second"]))
        self.stats = stats
        self.rng = rng
        self.down = {}          # scancode -> when it went down
        self.recent = deque()
        self.recent_keys = deque()   # (when, scancode) over MASH_WINDOW
        self.last_mash = -1e9
        self.session = None     # [start, presses] while someone is mashing
        self.last_key = -1e9
        self.esc_held = 0.0
        self.admin = AdminMenu()
        self.keystone = False   # squaring up the picture (the app says): keys move its corners
        self.events = []        # finished mash sessions, for the data log
        self.setup_sequence = []
        self.setup_last = -1e9

    def _spot(self, scancode):
        uv = SPOTS.get(scancode)
        if uv is None:
            uv = (self.rng.uniform(0.1, 0.9), self.rng.uniform(0.1, 0.9))
        return (0.06 + 0.88 * uv[0]) * self.w, (0.06 + 0.88 * uv[1]) * self.h

    def _command(self, ev):
        import pygame

        k = ev.key
        ch = (ev.unicode or "").lower()
        if k in (pygame.K_ESCAPE,):
            return ("close",) if self.kid_proof else ("quit",)
        if k == pygame.K_q:
            return ("quit",)
        if k == pygame.K_d:
            return ("debug",)
        if k == pygame.K_s:
            return ("snapshot",)
        if k in (pygame.K_n, pygame.K_TAB):
            return ("next",)
        if k == pygame.K_t:
            return ("scene", "test")
        if k == pygame.K_m:
            return ("cycle_mode",)
        if k == pygame.K_l:
            return ("night_skip",)
        if k == pygame.K_c:
            return ("calm_toggle",)
        if k == pygame.K_k:
            return ("keystone", "start")
        if ch and ch in "1234567890":
            from .scenes import SCENES

            i = (int(ch) - 1) % 10          # 1-9, then 0 for the tenth
            return ("scene_index", i) if i < len(SCENES) else None
        return None

    def handle(self, ev, now):
        import pygame

        out = []
        sc = getattr(ev, "scancode", 0) or 0
        if ev.type == pygame.KEYUP:
            self.down.pop(sc, None)
            return out
        if sc in (43, 58, 77):  # Tab, F1, End, one after another and nothing else: guided setup
            self.stats["keys"] += 1
            self.stats["keys_dropped"] += 1
            # A mashing child hits these three too, in every order: any other key in between, a key
            # still held down, or a gap of over 2 s starts the sequence again
            if now - self.setup_last > 2.0 or self.down or now - self.last_key < 1.0:
                self.setup_sequence = []
            self.setup_sequence.append(sc)
            self.setup_last = now
            if self.setup_sequence == [43, 58, 77]:
                self.setup_sequence = []
                return [("setup",)]
            if self.setup_sequence != [43, 58, 77][:len(self.setup_sequence)]:
                self.setup_sequence = [sc] if sc == 43 else []
            return []
        self.setup_sequence = []
        if sc in self.down and now - self.down[sc] < self.STUCK:   # auto-repeat of a held key
            return out
        self.down[sc] = now
        self.stats["keys"] += 1
        self.last_key = now
        self.recent.append(now)
        while self.recent and now - self.recent[0] > self.MASH_WINDOW:
            self.recent.popleft()
        self.recent_keys.append((now, sc))
        while self.recent_keys and now - self.recent_keys[0][0] > self.MASH_WINDOW:
            self.recent_keys.popleft()
        mashing = len(self.recent) >= self.MASH_KEYS or len(self.down) >= self.MASH_HELD
        if mashing:
            if self.session is None:
                self.session = [now, 0]
            self.session[1] += 1

        if self.keystone:
            # A small person: put it back as it was. (Not a grown-up tapping an arrow quickly - a
            # corner moves a little each press - but other keys, or a handful held down at once.)
            others = {k for _, k in self.recent_keys if k not in self.KEYSTONE_KEYS}
            if len(others) >= 3 or len(self.down) >= self.MASH_HELD:
                return [("keystone", "cancel")]
            k = ev.key
            ch = (ev.unicode or "").lower()
            arrows = {pygame.K_UP: "up", pygame.K_DOWN: "down", pygame.K_LEFT: "left", pygame.K_RIGHT: "right"}
            if k in arrows:
                return [("keystone", arrows[k])]
            if ch in ("1", "2", "3", "4"):
                return [("keystone", ch)]
            if k == pygame.K_r:
                return [("keystone", "reset")]
            if k in (pygame.K_RETURN, pygame.K_KP_ENTER):
                return [("keystone", "done")]
            if k == pygame.K_ESCAPE:
                return [("keystone", "cancel")]
            return out
        if self.admin.open:
            if mashing or (len(self.recent) >= 4 and now - self.recent[-4] < 0.5):
                self.admin.open = False      # a small person found the menu: close it
                return out
            self.admin.since = now
            cmd = self._command(ev)
            if cmd:
                if cmd[0] != "debug":
                    self.admin.open = False
                if cmd[0] != "close":
                    out.append(cmd)
            return out

        if not self.kid_proof:
            cmd = self._command(ev)
            if cmd:
                return [cmd]

        if mashing and now - self.last_mash >= self.MASH_COOLDOWN:
            self.last_mash = now
            self.stats["mashes"] += 1
            out.append(("mash",))
        if self.bucket.take(now):
            x, y = self._spot(sc)
            strength = 0.9 if sc == 44 else 0.6   # the space bar is the big one
            out.append(("splash", x, y, strength))
            self.stats["key_effects"] += 1
        else:
            self.stats["keys_dropped"] += 1
        return out

    def tick(self, dt, now):
        out = []
        # Bluetooth keyboards drop key-ups when they sleep or lose the link mid-mash. A key that
        # never comes back up would count as "held" for ever: forget it after a while.
        for sc in [s for s, t in self.down.items() if now - t > self.STUCK]:
            del self.down[sc]
        if self.session and now - self.last_key > self.MASH_END:
            start, n = self.session
            self.events.append({"seconds": round(self.last_key - start, 1), "presses": n})
            self.session = None
        if self.kid_proof and ESC in self.down and len(self.down) <= 2 and not self.admin.open:
            self.esc_held += dt
            if self.esc_held >= self.ESC_HOLD:
                self.esc_held = 0.0
                self.admin.open = True
                self.admin.since = now
                self.stats["admin_opens"] += 1
                out.append(("admin_open",))
        else:
            self.esc_held = 0.0
        if self.admin.open and now - self.admin.since > AdminMenu.TIMEOUT:
            self.admin.open = False
        return out


class Pointer:
    """The mouse as a visitor on the floor, with buttons and a wheel."""

    MIDDLE_HOLD = 1.2   # hold the wheel this long for the next scene
    NEXT_COOLDOWN = 5.0  # ...and not again for this long (a small hand clamped on the wheel)

    def __init__(self, size, ic, unit, stats, to_canvas=None):
        self.w, self.h = size
        self.unit = unit
        self.to_canvas = to_canvas or (lambda pos: pos)   # screen -> canvas (scaling, flips)
        self.enabled = bool(ic["mouse"])
        self.rot = int(ic["mouse_rotate"])
        self.idle = float(ic["idle_seconds"])
        self.show_cursor = bool(ic["cursor"])
        self.next_scene = bool(ic["mouse_next_scene"])
        self.last_next = -1e9
        self.stats = stats
        self.r = 34 * unit
        self.x, self.y = self.w / 2, self.h / 2
        self.px, self.py = self.x, self.y
        self.vx = self.vy = 0.0
        self.person = None
        self.last_move = -1e9
        self.buttons = {}
        self.mid_fired = False
        self.clicks = RateLimit(8, 12)
        self.wheel = RateLimit(25, 30)
        self.trail = deque(maxlen=10)
        self.alpha = 0.0
        self.session = None
        self.departed_session = None
        self._sprite = None

    def map(self, pos):
        """Window position -> floor position, turned to match how the mouse is held."""
        u, v = pos[0] / self.w - 0.5, pos[1] / self.h - 0.5
        if self.rot == 90:
            u, v = -v, u
        elif self.rot == 180:
            u, v = -u, -v
        elif self.rot == 270:
            u, v = v, -u
        return (min(1.0, max(0.0, u + 0.5)) * self.w, min(1.0, max(0.0, v + 0.5)) * self.h)

    def _wake(self, now):
        self.last_move = now
        if self.session is None:
            self.session = {"start": now, "clicks": 0, "scrolls": 0, "px": 0.0}

    def handle(self, ev, now):
        import pygame

        if not self.enabled:
            return []
        if ev.type == pygame.MOUSEMOTION:
            x, y = self.map(self.to_canvas(ev.pos))
            d = math.hypot(x - self.x, y - self.y)
            if d > 0.5:
                self.x, self.y = x, y
                self.stats["mouse_px"] += int(d)
                self._wake(now)
                self.session["px"] += d
            return []
        if ev.type == pygame.MOUSEWHEEL:
            dy = getattr(ev, "y", 0)
            if getattr(ev, "flipped", False):
                dy = -dy
            self._wake(now)
            if dy and self.wheel.take(now):
                self.stats["scrolls"] += 1
                self.session["scrolls"] += 1
                return [("scroll", self.x, self.y, max(-3, min(3, dy)))]
            return []
        b = getattr(ev, "button", 0)
        if b in (4, 5):  # old-style wheel "buttons": the MOUSEWHEEL event covers them
            return []
        if ev.type == pygame.MOUSEBUTTONDOWN:
            self._wake(now)
            if b == 2:
                self.buttons[2] = now
                self.mid_fired = False
                return []
            ok = self.clicks.take(now)
            if not ok:
                self.stats["clicks_dropped"] += 1
                return []
            self.session["clicks"] += 1
            if b in (1, 3):
                self.buttons[b] = now
                self.stats["clicks" if b == 1 else "right_clicks"] += 1
                return [("press", self.x, self.y, b)]
            self.stats["clicks"] += 1   # side buttons: a splash
            return [("splash", self.x, self.y, 0.8)]
        if ev.type == pygame.MOUSEBUTTONUP:
            self._wake(now)
            start = self.buttons.pop(b, None)
            if start is None:
                return []
            if b == 2:
                if not self.mid_fired and self.clicks.take(now):
                    self.stats["middle_clicks"] += 1
                    return [("press", self.x, self.y, 2)]
                return []
            return [("release", self.x, self.y, b, self.vx, self.vy)]
        return []

    def tick(self, dt, now):
        out = []
        if 2 in self.buttons and not self.mid_fired and now - self.buttons[2] >= self.MIDDLE_HOLD:
            self.mid_fired = True
            if self.next_scene and now - self.last_next >= self.NEXT_COOLDOWN:
                self.last_next = now
                out.append(("next",))
        if self.buttons and now - self.last_move > self.idle:
            # No mouse event for a long time with a button "down": the mouse slept or dropped its
            # link before the button-up arrived. Let go, so nothing stays stuck to the pointer.
            for b in list(self.buttons):
                if self.buttons.pop(b) is not None and b in (1, 3):
                    out.append(("release", self.x, self.y, b, 0.0, 0.0))
        k = min(1.0, dt * 12)
        self.vx += ((self.x - self.px) / max(dt, 1e-3) - self.vx) * k
        self.vy += ((self.y - self.py) / max(dt, 1e-3) - self.vy) * k
        step = math.hypot(self.x - self.px, self.y - self.py)
        self.px, self.py = self.x, self.y
        active = self.enabled and (now - self.last_move < self.idle or bool(self.buttons))
        if step > 1:
            self.trail.append((self.x, self.y, now))
        p = self.person
        if active:
            if p is None:
                p = self.person = Person(0, self.x, self.y, self.r, now, POINTER)
            speed = math.hypot(self.vx, self.vy)
            if speed > 40 * self.unit:
                p.still_since = now
                p.travel += step
                p.distance += step
            p.x, p.y, p.vx, p.vy, p.seen = self.x, self.y, self.vx, self.vy, now
            p.max_speed = max(p.max_speed, speed)
        elif p is not None:
            self.person = None
        if not active and self.session:
            s = self.session
            self.departed_session = {"seconds": round(self.last_move - s["start"], 1), "clicks": s["clicks"],
                                     "scrolls": s["scrolls"], "distance_px": round(s["px"])}
            self.session = None
        fade = 1.0 if now - self.last_move < self.idle - 1.5 or self.buttons else 0.0
        self.alpha += (fade - self.alpha) * min(1.0, dt * 4)
        if self.alpha > 0.985:
            self.alpha = 1.0
        return out

    def take_session(self):
        s, self.departed_session = self.departed_session, None
        return s

    def visitor(self):
        return self.person

    def draw(self, surf, now):
        if not self.show_cursor or self.alpha < 0.02:
            return
        import pygame

        u = self.unit
        if self._sprite is None:
            r = int(16 * u)
            s = pygame.Surface((r * 2 + 8, r * 2 + 8), pygame.SRCALPHA)
            c = (r + 4, r + 4)
            pygame.draw.circle(s, (0, 0, 0, 160), c, r + 3)
            pygame.draw.circle(s, (255, 255, 255, 255), c, r, max(2, int(3 * u)))
            pygame.draw.circle(s, (150, 230, 255, 255), c, max(2, int(4 * u)))
            dot = pygame.Surface((int(10 * u) + 2,) * 2, pygame.SRCALPHA)
            pygame.draw.circle(dot, (190, 240, 255, 255), dot.get_rect().center, int(4 * u))
            self._sprite, self._dot = s, dot
        for x, y, t in self.trail:
            age = now - t
            if age < 0.5:
                self._dot.set_alpha(int(180 * (1 - age / 0.5) * self.alpha))
                surf.blit(self._dot, self._dot.get_rect(center=(x, y)))
        self._sprite.set_alpha(int(255 * self.alpha))
        surf.blit(self._sprite, self._sprite.get_rect(center=(self.x, self.y)))
        if 2 in self.buttons and not self.mid_fired and self.next_scene and now - self.last_next >= self.NEXT_COOLDOWN:
            f = min(1.0, (now - self.buttons[2]) / self.MIDDLE_HOLD)
            if f > 0.15:
                rr = 26 * u
                rect = pygame.Rect(0, 0, rr * 2, rr * 2)
                rect.center = (self.x, self.y)
                pygame.draw.arc(surf, (255, 220, 120), rect, math.pi / 2, math.pi / 2 + f * math.tau,
                                max(3, int(4 * u)))
                text(surf, "next scene", (self.x, self.y + rr + 14 * u), int(20 * u), (255, 220, 120))


class Interaction:
    """Owns the keyboard, the mouse and the floor messages for the main loop."""

    def __init__(self, size, cfg, rng, unit, to_canvas=None):
        ic = cfg["input"]
        self.stats = new_stats()
        self.keys = Keyboard(size, ic, self.stats, rng)
        self.pointer = Pointer(size, ic, unit, self.stats, to_canvas)
        self.toast = Toast()
        self.unit = unit

    def handle(self, ev, now):
        import pygame

        if ev.type in (pygame.KEYDOWN, pygame.KEYUP):
            return self.keys.handle(ev, now)
        if ev.type in (pygame.MOUSEMOTION, pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.MOUSEWHEEL):
            return self.pointer.handle(ev, now)
        return []

    def tick(self, dt, now):
        self.toast.tick(dt)
        return self.keys.tick(dt, now) + self.pointer.tick(dt, now)

    def take_stats(self):
        s, self.stats = self.stats, new_stats()
        self.keys.stats = self.pointer.stats = self.stats
        return s

    def covers(self, x, y):
        """Is (x, y) on something we drew ourselves (pointer, message, menu)? Movement there is
        the projection changing, not a person: the camera's motion detector should ignore it."""
        p = self.pointer
        if p.alpha > 0.05 and p.show_cursor and math.hypot(x - p.x, y - p.y) < 60 * self.unit:
            return True
        margin = 40 * self.unit
        for box in (self.toast.box, self.keys.admin.box if self.keys.admin.open else None):
            if box is not None and box.inflate(margin, margin).collidepoint(x, y):
                return True
        return False

    def draw(self, surf, now, mode):
        self.pointer.draw(surf, now)
        self.toast.draw(surf, self.unit)
        if self.keys.admin.open:
            self.keys.admin.draw(surf, self.unit, mode)
