"""Bowling: a lane on the floor with the ten pin-spot dots.

mode = "game":  virtual pins stand on the dots. To bowl, stand on the approach (left end).
                A ball appears at your feet; walk toward the pins and it rolls off at your pace,
                or wait at the foul line and it bowls itself. A real ball the camera can see
                (COCO "sports ball") also knocks the pins down, and so do feet. Standard
                10-frame scoring is kept along the top, and a demo ball rolls when the lane is idle.
mode = "spots": just the lane and the numbered pin spots, bright enough to stand real
                toy pins on.
"""
from __future__ import annotations

import math

import numpy as np
import pygame

from .common import Scene, disc, edge_fade, lw, mix, noise, poly, to_surface

BALL_COLORS = [(40, 70, 200), (150, 40, 170), (200, 40, 50), (20, 140, 130), (230, 140, 30)]
BRIGHT_BALLS = [(90, 160, 255), (225, 110, 255), (255, 100, 100), (70, 230, 200), (255, 180, 70)]  # for dark floors
PIN_PROFILE = (0.55, 0.85, 1.0, 0.95, 0.75, 0.5, 0.42, 0.48, 0.55, 0.5, 0.25)  # base -> head, lying down


# ---------------------------------------------------------------------------- scoring
class Game:
    """Ten-pin scoring. add(pins) returns "continue", "reset" (new rack) or "over"."""

    def __init__(self):
        self.frames = [[] for _ in range(10)]
        self.frame = 0
        self.over = False

    def add(self, pins):
        f = self.frames[self.frame]
        f.append(pins)
        if self.frame < 9:
            if (len(f) == 1 and pins == 10) or len(f) == 2:
                self.frame += 1
                return "reset"
            return "continue"
        # Tenth frame: up to three balls
        if len(f) == 1:
            return "reset" if pins == 10 else "continue"
        if len(f) == 2:
            if f[0] == 10:
                return "reset" if pins == 10 else "continue"
            if f[0] + f[1] == 10:
                return "reset"
        self.over = True
        return "over"

    def standing_after(self):
        """Pins still up in the current frame (for the bonus-ball rules)."""
        f = self.frames[self.frame] if self.frame < 10 else []
        if not f:
            return 10
        if self.frame < 9:
            return 10 - f[0]
        rem = 10
        for r in f:
            rem = 10 if r == rem else rem - r
        return rem

    def totals(self):
        rolls = [r for f in self.frames for r in f]
        out, total, i = [], 0, 0
        for n in range(10):
            f = self.frames[n]
            if not f:
                break
            if n < 9:
                if f[0] == 10:
                    if len(rolls) < i + 3:
                        break
                    total += 10 + rolls[i + 1] + rolls[i + 2]
                    i += 1
                elif len(f) == 2:
                    if f[0] + f[1] == 10:
                        if len(rolls) < i + 3:
                            break
                        total += 10 + rolls[i + 2]
                    else:
                        total += f[0] + f[1]
                    i += 2
                else:
                    break
            else:
                if not self.over:
                    break
                total += sum(f)
            out.append(total)
        return out

    def marks(self, n):
        f = self.frames[n]
        out = []
        for k, r in enumerate(f):
            prev_fresh = k == 0 or (n == 9 and (f[k - 1] == 10 or (k == 2 and f[0] + f[1] == 10)))
            if r == 10 and prev_fresh:
                out.append("X")
            elif not prev_fresh and r + f[k - 1] == 10:
                out.append("/")
            else:
                out.append("-" if r == 0 else str(r))
        return out


# ---------------------------------------------------------------------------- objects
class Pin:
    __slots__ = ("num", "hx", "hy", "x", "y", "vx", "vy", "up", "angle", "spin", "fall", "out", "drop", "wobble")

    def __init__(self, num, x, y):
        self.num, self.hx, self.hy = num, x, y
        self.reset()

    def reset(self):
        self.x, self.y = self.hx, self.hy
        self.vx = self.vy = 0.0
        self.up = True
        self.angle = 0.0
        self.spin = 0.0
        self.fall = 0.0     # seconds since it fell
        self.out = 0.0      # >0: dropped in the gutter/pit, fading
        self.drop = 0.0     # >0: being lowered by the pinsetter
        self.wobble = 0.0


class Ball:
    def __init__(self, x, y, r, color):
        self.x, self.y, self.r, self.color = x, y, r, color
        self.vx = self.vy = 0.0
        self.state = "held"  # held / rolling / gutter
        self.holder = None
        self.phase = 0.0
        self.trail = []


class Bowling(Scene):
    name = "bowling"
    title = "Bowling"

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        bc = cfg["bowling"]
        self.mode = bc["mode"]
        self.lines_only = bc["lane"] == "lines"  # your floor is the lane: project only the markings
        self.attract = bool(bc["attract"])
        W, H = self.w, self.h
        self.yc = 0.56 * H if self.mode == "game" else 0.5 * H
        self.half = 0.29 * H                    # half the lane width (41.5 in)
        self.k = 2 * self.half / 41.5           # pixels per inch
        self.pr = 2.4 * self.k                  # pin radius
        self.br = 4.3 * self.k                  # ball radius
        self.gutter = 9 * self.unit + self.k * 2
        self.x0 = 0.02 * W                      # start of the approach
        self.xf = 0.24 * W                      # foul line
        self.xh = 0.66 * W                      # head pin
        self.xe = 0.95 * W                      # end of the pin deck
        self.pins = []
        num = 1
        for row in range(4):
            for j in range(row + 1):
                self.pins.append(Pin(num, self.xh + row * 10.39 * self.k, self.yc + (j - row / 2) * 12 * self.k))
                num += 1
        self.bg = self._background()
        self.game = Game()
        self.demo = False
        self.ball = None
        self.phase = "ready"
        self.t_phase = 0.0
        self.idle = 0.0
        self.zone_time = {}
        self.standing_before = 10
        self.banner = ("", 0.0)
        self.sweep = 0.0
        self.sweep_full = False
        self.final_shown = 0.0
        self.real_balls = []
        self.went_gutter = False
        self.counters = {"rolls": 0, "strikes": 0, "spares": 0, "gutters": 0, "games": 0, "kicks": 0}

    # ------------------------------------------------------------------ lane
    def _background(self):
        if self.lines_only:
            return self._lines_background()
        W, H, k = self.w, self.h, self.k
        rng = np.random.default_rng(self.rng.randrange(1 << 30))
        img = np.zeros((H, W, 3), np.float32)
        img[...] = (8, 8, 10)
        y0, y1 = int(self.yc - self.half), int(self.yc + self.half)
        x0, xe = int(self.x0), int(self.xe)
        boards = 39
        bw = (y1 - y0) / boards
        grain = noise(W, H, 40, rng)
        maple, pine = np.array([172, 132, 86], np.float32), np.array([146, 104, 64], np.float32)
        xs = np.arange(W)
        mix_x = np.clip((xs - (self.xf + 60)) / 80, 0, 1) * np.clip((self.xh - 70 - xs) / 80, 0, 1)
        wood = maple[None, :] * (1 - mix_x[:, None]) + pine[None, :] * mix_x[:, None]   # (W, 3)
        for b in range(boards):
            ya, yb = int(y0 + b * bw), int(y0 + (b + 1) * bw)
            tone = rng.uniform(0.9, 1.06)
            img[ya:yb, x0:xe] = wood[None, x0:xe] * tone * (0.92 + 0.12 * grain[ya:yb, x0:xe, None])
            img[ya, x0:xe] *= 0.82  # seam between boards
        img[y0:y1, x0:xe] *= 0.7    # keep the wood from glaring on the floor
        for side in (-1, 1):        # gutters
            ga, gb = (y0 - int(self.gutter), y0) if side < 0 else (y1, y1 + int(self.gutter))
            img[ga:gb, x0 + int((self.xf - x0) * 0.98):xe] = (34, 34, 40)
        img[:, xe:] = (12, 12, 12)  # pit
        surf = to_surface(edge_fade(img, 0.03))

        dark = (56, 36, 20)
        pygame.draw.line(surf, (20, 20, 24), (self.xf, y0 - self.gutter), (self.xf, y1 + self.gutter), max(3, int(3 * self.unit)))
        board_y = lambda n: self.yc + (n - 20) * 41.5 / 39 * k  # noqa: E731  (board 20 = centre)
        for n in (3, 5, 8, 11, 14, 26, 29, 32, 35, 37):  # approach dots
            for x in (self.xf - 28 * self.unit, self.xf - 80 * self.unit):
                pygame.draw.circle(surf, dark, (x, board_y(n)), 3 * self.unit)
        xa = self.xf + 0.3 * (self.xh - self.xf)  # target arrows (chevron)
        for n in (5, 10, 15, 20, 25, 30, 35):
            ax = xa + (20 - abs(n - 20)) * 4.5 * self.unit
            y = board_y(n)
            s = 7 * self.unit
            pygame.draw.polygon(surf, dark, [(ax + s * 1.8, y), (ax - s, y - s * 0.7), (ax - s, y + s * 0.7)])
        for n in (3, 5, 8, 11, 14, 26, 29, 32, 35, 37):  # lane dots
            pygame.draw.circle(surf, dark, (self.xf + 0.12 * (self.xh - self.xf), board_y(n)), 2.5 * self.unit)
        for p in self.pins:  # the pin spots
            pygame.draw.circle(surf, (40, 26, 14), (p.hx, p.hy), self.pr * 0.42)
        return surf

    def _lines_background(self):
        """Just the markings, bright and bold: on a wooden floor the floor itself is the lane."""
        W, H, k, u = self.w, self.h, self.k, self.unit
        surf = pygame.Surface((W, H))
        surf.fill((0, 0, 0))
        y0, y1 = self.yc - self.half, self.yc + self.half
        mark = (245, 228, 170)
        edge = (235, 235, 235)
        for y in (y0, y1):  # lane edges, and the outside of each gutter
            pygame.draw.line(surf, edge, (self.xf, y), (self.xe, y), lw(self, 2))
            yy = y - self.gutter if y == y0 else y + self.gutter
            pygame.draw.line(surf, (120, 120, 130), (self.xf, yy), (self.xe, yy), lw(self, 1))
        pygame.draw.line(surf, (235, 60, 50), (self.xf, y0 - self.gutter), (self.xf, y1 + self.gutter), lw(self, 3))
        pygame.draw.line(surf, (120, 120, 130), (self.xe, y0), (self.xe, y1), lw(self, 1))
        board_y = lambda n: self.yc + (n - 20) * 41.5 / 39 * k  # noqa: E731
        for n in (3, 5, 8, 11, 14, 26, 29, 32, 35, 37):
            for x in (self.xf - 28 * u, self.xf - 80 * u):
                pygame.draw.circle(surf, mark, (x, board_y(n)), 4 * u)
            pygame.draw.circle(surf, mark, (self.xf + 0.12 * (self.xh - self.xf), board_y(n)), 3.5 * u)
        xa = self.xf + 0.3 * (self.xh - self.xf)
        for n in (5, 10, 15, 20, 25, 30, 35):
            ax = xa + (20 - abs(n - 20)) * 4.5 * u
            y = board_y(n)
            s = 9 * u
            pygame.draw.polygon(surf, mark, [(ax + s * 1.8, y), (ax - s, y - s * 0.7), (ax - s, y + s * 0.7)])
        for p in self.pins:  # the pin spots, as rings you can see
            pygame.draw.circle(surf, (230, 230, 230), (p.hx, p.hy), self.pr * 0.75, lw(self, 1))
        return surf

    # ------------------------------------------------------------------ helpers
    def _in_lane(self, x, y, margin=0.0):
        return self.x0 - margin < x < self.xe + margin and abs(y - self.yc) < self.half + self.gutter + margin

    def _standing(self):
        return sum(1 for p in self.pins if p.up and not p.out)

    def _new_ball(self, x, y):
        self.ball = Ball(x, y, self.br, self.rng.choice(BRIGHT_BALLS if self.outline else BALL_COLORS))

    def _roll(self, vx, vy):
        b = self.ball
        b.state = "rolling"
        b.vx, b.vy = vx, vy
        b.holder = None
        self._start_roll()

    def _start_roll(self):
        if self.phase == "ready":
            self.phase = "rolling"
            self.t_phase = 0.0
            self.went_gutter = False
            self.standing_before = self._standing()
            self.count("rolls")

    def poke(self, x, y):
        if self.mode == "game" and self.phase == "ready" and self.ball is None:
            self._new_ball(self.xf - 20, y if abs(y - self.yc) < self.half else self.yc)
            self._roll(520 * self.unit, self.rng.uniform(-20, 20) * self.unit)

    # Mouse: press to pick up the ball, drag toward the pins and let go to bowl
    def press(self, x, y, button):
        if self.mode != "game":
            return
        if button == 1 and self.phase == "ready" and self.ball is None:
            if self.demo:
                self.game = Game()
                self.demo = False
            by = max(self.yc - self.half * 0.8, min(self.yc + self.half * 0.8, y))
            self._new_ball(min(x, self.xf - 10 * self.unit), by)
            self.ball.holder = "pointer"
            self.ball.hold_t = 0.0
            self.count("grabs")
        elif button == 3 and self.phase == "ready" and self.ball is None:   # start a new game
            # (Not just new pins mid-frame: the second ball could then knock down 10 more and the
            # frame would score 17.)
            self.game = Game()
            self.demo = False
            self.standing_before = 10
            for i, p in enumerate(self.pins):
                p.reset()
                p.drop = 0.2 + i * 0.03
            self.say("New game")
            self.count("racks")
        elif button == 1:
            self.poke(x, y)

    def release(self, x, y, button, vx, vy):
        b = self.ball
        held_by_mouse = b is not None and b.state == "held" and (
            b.holder == "pointer" or getattr(b.holder, "cls", None) == -2)
        if button != 1 or not held_by_mouse:
            return
        u = self.unit
        speed = max(360 * u, min(760 * u, vx * 1.1)) if vx > 60 * u else 460 * u
        self._roll(speed, max(-110 * u, min(110 * u, vy * 0.4)))

    def scroll(self, x, y, dy):
        """Steer a rolling ball (a little - it's a heavy ball)."""
        b = self.ball
        if b is not None and b.state == "rolling":
            b.vy = max(-160 * self.unit, min(160 * self.unit, b.vy - dy * 22 * self.unit))
            self.count("steers")

    def _knock(self, pin, nx, ny, speed):
        a = math.atan2(ny, nx) + self.rng.uniform(-0.35, 0.35)
        pin.up = False
        pin.vx, pin.vy = math.cos(a) * speed, math.sin(a) * speed
        pin.angle = a
        pin.spin = self.rng.uniform(-4, 4)
        pin.fall = 0.0
        if self.phase == "ready":
            self.count("kicks")
            self._start_roll()

    # ------------------------------------------------------------------ simulation
    def update(self, dt, people, now):
        self.now = now
        if self.mode == "spots":
            return
        u = self.unit
        if self.ball and self.ball.holder == "pointer":   # the mouse picked it up: it follows the pointer
            self.ball.holder = next((p for p in people if p.cls == -2), None)
            if self.ball.holder is None:
                self.ball = None
        bodies = []    # kinematic: (x, y, vx, vy, r)
        self.real_balls = []
        for p in people:
            if p.cls == 36:  # a real ball the camera can see
                self.real_balls.append(p)
                bodies.append((p.x, p.y, p.vx, p.vy, max(p.r * 0.8, self.br * 0.8)))
                if p.vx > 80 * u and p.x > self.xf and self._in_lane(p.x, p.y):
                    self._start_roll()
            elif self._in_lane(p.x, p.y, 20 * u) and p.x > self.xf:
                bodies.append((p.x, p.y, p.vx, p.vy, p.r * 0.7))
        self._players(dt, people)

        n = 3
        h = dt / n
        for _ in range(n):
            self._physics(h, bodies)

        b = self.ball
        if b:
            if b.state == "held" and b.holder is not None:
                b.x += (b.holder.x + b.holder.r * 0.6 - b.x) * min(1, dt * 10)
                b.y += (b.holder.y - b.y) * min(1, dt * 10)
            if b.state != "held":
                b.phase += math.hypot(b.vx, b.vy) * dt / b.r
                b.trail.append((b.x, b.y))
                b.trail = b.trail[-8:]
            if b.x > self.xe + b.r or b.x < -b.r * 3 or abs(b.y - self.yc) > self.h:
                self.ball = None
        for p in self.pins:
            if not p.up:
                p.fall += dt
            if p.out:
                p.out += dt
            if p.drop > 0:
                p.drop = max(0.0, p.drop - dt)
            p.wobble = max(0.0, p.wobble - dt)
        self._flow(dt, people)

    def _players(self, dt, people):
        """Walk-up bowling: stand on the approach, then walk toward the pins."""
        u = self.unit
        if self.phase != "ready":
            self.zone_time.clear()
            return
        humans = [p for p in people if p.cls != 36]
        b = self.ball
        if b is None:
            for p in humans:
                if p.x < self.xf + 10 * u and abs(p.y - self.yc) < self.half + 70 * u:
                    self.zone_time[p.pid] = self.zone_time.get(p.pid, 0.0) + dt
                    if self.zone_time[p.pid] > 0.5:
                        if self.demo:  # a real player: start a fresh game
                            self.game = Game()
                            self.demo = False
                        self._new_ball(p.x + p.r * 0.6, p.y)
                        self.ball.holder = p
                        self.ball.hold_t = 0.0
                        break
            return
        if b.state != "held":
            return
        hp = b.holder
        if hp is None or hp not in people:
            self.ball = None  # they walked off
            return
        b.hold_t = getattr(b, "hold_t", 0.0) + dt
        speed = math.hypot(hp.vx, hp.vy)
        if hp.x > self.xf - 15 * u and hp.vx > 50 * u:
            self._roll(min(720 * u, max(320 * u, hp.vx * 3.2)), max(-90 * u, min(90 * u, hp.vy * 1.2)))
        elif hp.x > self.xf - 70 * u and speed < 30 * u and b.hold_t > 1.5:
            self._roll(460 * u, self.rng.uniform(-20, 20) * u)  # waiting at the line: bowl it for them
        elif hp.x < self.x0 - 40 * u or abs(hp.y - self.yc) > self.half + 140 * u:
            self.ball = None

    def _physics(self, h, bodies):
        u = self.unit
        pr = self.pr
        b = self.ball
        movers = list(bodies)
        if b and b.state in ("rolling", "gutter"):
            b.x += b.vx * h
            b.y += b.vy * h
            if b.state == "rolling" and abs(b.y - self.yc) > self.half - b.r * 0.4 and b.x < self.xh - pr * 2:
                b.state = "gutter"  # off the edge before the pins
                self.went_gutter = True
                b.y = self.yc + math.copysign(self.half + self.gutter * 0.5, b.y - self.yc)
                b.vy = 0.0
            if b.state == "rolling":
                movers.append((b.x, b.y, b.vx, b.vy, b.r, b))
        for m in movers:
            mx, my, mvx, mvy, mr = m[:5]
            ball = m[5] if len(m) > 5 else None
            for p in self.pins:
                if p.out or p.drop > 0:
                    continue
                rr = mr + (pr if p.up else pr * 1.3)
                dx, dy = p.x - mx, p.y - my
                if abs(dx) > rr or abs(dy) > rr:
                    continue
                d = math.hypot(dx, dy) or 1.0
                if d >= rr:
                    continue
                nx, ny = dx / d, dy / d
                rel = (mvx - p.vx) * nx + (mvy - p.vy) * ny
                if p.up:
                    if rel > 25 * u:
                        self._knock(p, nx, ny, max(rel * 1.2, 150 * u))
                        if ball:
                            ball.vx -= nx * rel * 0.12
                            ball.vy -= ny * rel * 0.12
                    else:
                        p.wobble = 0.3
                else:
                    if rel > 0:
                        p.vx += nx * rel * 1.5
                        p.vy += ny * rel * 1.5
                        p.spin += self.rng.uniform(-3, 3)
                        if ball:
                            ball.vx -= nx * rel * 0.3
                            ball.vy -= ny * rel * 0.3
                    p.x += nx * (rr - d)
                    p.y += ny * (rr - d)
        # Fallen pins slide, spin, knock others and drop into the gutter or pit
        moving = [p for p in self.pins if not p.up and not p.out]
        for p in moving:
            p.x += p.vx * h
            p.y += p.vy * h
            f = max(0.0, 1.0 - 1.6 * h)
            p.vx *= f
            p.vy *= f
            p.angle += p.spin * h
            p.spin *= f
            if abs(p.y - self.yc) > self.half + 2 or p.x > self.xe:
                p.out = 1e-3
                continue
            sp = math.hypot(p.vx, p.vy)
            for q in self.pins:
                if q is p or q.out or q.drop > 0:
                    continue
                rr = pr * (2.2 if q.up else 2.4)
                dx, dy = q.x - p.x, q.y - p.y
                if abs(dx) > rr or abs(dy) > rr:
                    continue
                d = math.hypot(dx, dy) or 1.0
                if d >= rr:
                    continue
                nx, ny = dx / d, dy / d
                if q.up:
                    if sp > 40 * u:
                        self._knock(q, nx, ny, sp * 0.75)
                        p.vx *= 0.6
                        p.vy *= 0.6
                    else:
                        q.wobble = 0.3
                else:
                    rel = (p.vx - q.vx) * nx + (p.vy - q.vy) * ny
                    if rel > 0:  # equal masses: swap the normal components
                        p.vx -= nx * rel
                        p.vy -= ny * rel
                        q.vx += nx * rel
                        q.vy += ny * rel
                    q.x += nx * (rr - d) * 0.5
                    q.y += ny * (rr - d) * 0.5
                    p.x -= nx * (rr - d) * 0.5
                    p.y -= ny * (rr - d) * 0.5

    def _flow(self, dt, people):
        """The game: wait for pins to settle, score the roll, sweep, reset."""
        u = self.unit
        self.t_phase += dt
        b = self.ball
        if self.banner[1] > 0:
            self.banner = (self.banner[0], self.banner[1] - dt)
        if self.phase == "ready":
            if people:
                self.idle = 0.0
            else:
                self.idle += dt
            if self.attract and self.idle > 10 and b is None and not self.game.frames[0]:
                self.demo = True
            if self.attract and self.demo and self.idle > 6 and b is None:
                self.idle = 0.0
                self._new_ball(self.xf - 30 * u, self.yc + self.rng.uniform(-40, 40) * u)
                self._roll(self.rng.uniform(470, 600) * u, self.rng.uniform(-30, 30) * u)
        elif self.phase == "rolling":
            settled = all(p.up or p.out or math.hypot(p.vx, p.vy) < 6 * u for p in self.pins)
            ball_done = self.ball is None or self.ball.state == "held"
            real_done = not any(rb.x < self.xe and rb.vx > 30 * u for rb in self.real_balls)
            if (ball_done and real_done and settled and self.t_phase > 1.2) or self.t_phase > 9:
                self._score()
        elif self.phase == "sweep":
            on_deck = any(p.cls != 36 and p.x > self.xh - self.pr * 3 and self._in_lane(p.x, p.y) for p in people)
            if self.t_phase > 0.7:
                for p in self.pins:  # the bar clears the fallen pins
                    if not p.up:
                        p.out = max(p.out, 0.25)
            if self.t_phase > 1.4 and not on_deck:
                if self.sweep_full:
                    for i, p in enumerate(self.pins):
                        p.reset()
                        p.drop = 0.35 + i * 0.03
                if self.game.over:
                    self.phase = "final"
                else:
                    self.phase = "ready"
                self.t_phase = 0.0
                self.ball = None
        elif self.phase == "final":
            if self.t_phase > 5:
                self.game = Game()
                self.count("games")
                self.phase = "ready"
                self.t_phase = 0.0

    def _score(self):
        knocked = max(0, self.standing_before - self._standing())
        first = len(self.game.frames[self.game.frame]) == 0 if self.game.frame < 10 else True
        prev = self.game.frames[self.game.frame][-1] if not first and self.game.frame < 10 else None
        result = self.game.add(knocked)
        if knocked == 10 or (first and knocked == self.standing_before == 10):
            self.banner = ("STRIKE!", 2.5)
            self.count("strikes")
        elif not first and prev is not None and prev != 10 and prev + knocked == 10:
            self.banner = ("SPARE!", 2.5)
            self.count("spares")
        elif knocked == 0:
            if self.went_gutter:
                self.banner = ("GUTTER BALL", 2.0)
                self.count("gutters")
            else:
                self.banner = ("MISSED!", 2.0)
        else:
            self.banner = (f"{knocked} PIN{'S' if knocked != 1 else ''}", 1.8)
        self.sweep_full = result in ("reset", "over")
        if result == "over":
            total = self.game.totals()[-1] if self.game.totals() else 0
            self.banner = (f"FINAL SCORE {total}", 5.0)
        self.phase = "sweep"
        self.t_phase = 0.0

    # ------------------------------------------------------------------ drawing
    def draw(self, surf):
        from ..ui import text

        surf.blit(self.bg, (0, 0))
        u = self.unit
        if self.mode == "spots":
            for p in self.pins:
                pygame.draw.circle(surf, (250, 250, 250), (p.hx, p.hy), self.pr + 3 * u, max(2, int(3 * u)))
                pygame.draw.circle(surf, (250, 250, 250), (p.hx, p.hy), self.pr * 0.3)
                text(surf, str(p.num), (p.hx - self.pr * 1.7, p.hy), int(22 * u), (200, 200, 200))
            text(surf, "Stand a pin on each ring", ((self.xf + self.xh) / 2, self.yc), int(30 * u), (210, 200, 180))
            return
        # Sweep bar
        if self.phase == "sweep":
            t = min(1.0, self.t_phase / 1.4)
            reach = math.sin(t * math.pi)
            bx = self.xe - reach * (self.xe - self.xh + self.pr * 3)
            pygame.draw.rect(surf, (52, 52, 58), (bx - 6 * u, self.yc - self.half - 4 * u, 12 * u, 2 * self.half + 8 * u))
        pins = sorted(self.pins, key=lambda p: p.up)  # fallen first, standing on top
        for p in pins:
            self._draw_pin(surf, p)
        b = self.ball
        if b:
            for i, (tx, ty) in enumerate(b.trail[:-1]):
                pygame.draw.circle(surf, mix((60, 44, 28), b.color, i / 12), (tx, ty), b.r * (0.4 + i * 0.05))
            if self.outline:
                disc(surf, (240, 240, 240), (b.x, b.y), b.r + lw(self, 1.5), self.aa)
            else:
                pygame.draw.circle(surf, (10, 8, 6), (b.x + 4 * u, b.y + 5 * u), b.r)
            disc(surf, b.color, (b.x, b.y), b.r, self.aa)
            pygame.draw.circle(surf, mix(b.color, (255, 255, 255), 0.35), (b.x - b.r * 0.1, b.y - b.r * 0.1), b.r * 0.8)
            pygame.draw.circle(surf, b.color, (b.x + b.r * 0.08, b.y + b.r * 0.08), b.r * 0.72)
            for k in range(3):  # finger holes, rolling round
                a = b.phase + k * 0.5
                hx = b.x + math.cos(a) * b.r * 0.45 * math.cos(b.phase * 0.7)
                hy = b.y + math.sin(a) * b.r * 0.45
                pygame.draw.circle(surf, (14, 14, 18), (hx, hy), b.r * 0.12)
            pygame.draw.circle(surf, (255, 255, 255), (b.x - b.r * 0.4, b.y - b.r * 0.45), b.r * 0.12)
        for rb in self.real_balls:  # show that a real ball is being tracked
            pygame.draw.circle(surf, (255, 230, 120), (rb.x, rb.y), rb.r + 6 * u, 2)
        # Prompt, banner and scoreboard
        if self.phase == "ready" and b is None and not self.demo and int(self.now * 1.5) % 2 == 0:
            text(surf, "STAND HERE TO BOWL", ((self.x0 + self.xf) / 2, self.yc), int(24 * u), (230, 220, 190))
        elif self.phase == "ready" and b is None and self.demo:
            text(surf, "STAND HERE TO PLAY", ((self.x0 + self.xf) / 2, self.yc), int(24 * u), (230, 220, 190))
        msg, left = self.banner
        if left > 0 and msg:
            fade = min(1.0, left / 0.5)
            text(surf, msg, ((self.xf + self.xh) / 2, self.yc), int(64 * u), mix((60, 44, 28), (255, 240, 200), fade))
        self._draw_scoreboard(surf)

    def _draw_pin(self, surf, p):
        u = self.unit
        pr = self.pr
        if p.out:
            if p.out > 0.3:
                return
            fade = 1.0 - p.out / 0.3
        else:
            fade = 1.0
        white = mix((60, 44, 28), (245, 245, 240), fade)
        red = mix((60, 44, 28), (210, 30, 30), fade)
        if p.up:
            s = 1.0 - p.drop / 0.4 if p.drop > 0 else 1.0
            jx = math.sin(self.now * 60) * 1.5 * u if p.wobble > 0 else 0.0
            x, y = p.x + jx, p.y
            pygame.draw.circle(surf, (14, 10, 8), (x + 4 * u, y + 5 * u), pr * s)
            disc(surf, white, (x, y), pr * s, self.aa)
            pygame.draw.circle(surf, red, (x, y), pr * 0.62 * s, max(1, int(2 * u)))
            pygame.draw.circle(surf, mix(white, (180, 180, 180), 0.3), (x, y), pr * 0.45 * s)
            pygame.draw.circle(surf, white, (x - pr * 0.12, y - pr * 0.12), pr * 0.3 * s)
            return
        # Lying down: a pin-shaped silhouette along its angle (grows as it tips over)
        t = min(1.0, p.fall / 0.15)
        length = pr * 2 * (1.0 + 2.1 * t)
        ca, sa = math.cos(p.angle), math.sin(p.angle)
        n = len(PIN_PROFILE)
        left, right = [], []
        for i, wdt in enumerate(PIN_PROFILE):
            d = -length / 2 + length * i / (n - 1)
            wr = wdt * pr
            left.append((p.x + ca * d - sa * wr, p.y + sa * d + ca * wr))
            right.append((p.x + ca * d + sa * wr, p.y + sa * d - ca * wr))
        outline = left + right[::-1]
        pygame.draw.polygon(surf, (14, 10, 8), [(x + 3 * u, y + 4 * u) for x, y in outline])
        poly(surf, white, outline, self.aa)
        for frac in (0.6, 0.67):
            d = -length / 2 + length * frac
            wr = 0.5 * pr
            pygame.draw.line(surf, red, (p.x + ca * d - sa * wr, p.y + sa * d + ca * wr),
                             (p.x + ca * d + sa * wr, p.y + sa * d - ca * wr), max(1, int(2 * u)))

    def _draw_scoreboard(self, surf):
        from ..ui import text

        u = self.unit
        g = self.game
        totals = g.totals()
        x0, y0 = 14 * u, 8 * u
        bw = (self.w - 28 * u) / 11
        bh = 50 * u
        for n in range(10):
            x = x0 + n * bw
            cur = n == min(g.frame, 9) and not g.over
            box = ((200, 200, 210) if cur else (120, 120, 130)) if self.outline else \
                ((70, 70, 80) if cur else (40, 40, 46))
            pygame.draw.rect(surf, box, (x, y0, bw - 3 * u, bh), 2, border_radius=int(4 * u))
            text(surf, str(n + 1), (x + 9 * u, y0 + 10 * u), int(16 * u), (130, 130, 140))
            marks = g.marks(n)
            for k, m in enumerate(marks):
                text(surf, m, (x + bw - (len(marks) - k) * 16 * u - 2 * u, y0 + 12 * u), int(22 * u), (230, 230, 230))
            if n < len(totals):
                text(surf, str(totals[n]), (x + bw / 2, y0 + 35 * u), int(26 * u), (250, 236, 180))
        x = x0 + 10 * bw
        pygame.draw.rect(surf, (40, 40, 46), (x, y0, bw - 3 * u, bh), 2, border_radius=int(4 * u))
        text(surf, "DEMO" if self.demo else "TOTAL", (x + bw / 2, y0 + 12 * u), int(16 * u), (130, 130, 140))
        if totals:
            text(surf, str(totals[-1]), (x + bw / 2, y0 + 35 * u), int(28 * u), (255, 240, 190))

    # ------------------------------------------------------------------ interface
    def self_motion_near(self, x, y):
        b = self.ball
        if b and (b.x - x) ** 2 + (b.y - y) ** 2 < (b.r * 1.5) ** 2:
            return True
        if self.phase == "sweep" and x > self.xh - self.pr * 4:
            return True
        return any(not p.up and not p.out and (p.x - x) ** 2 + (p.y - y) ** 2 < (self.pr * 3) ** 2
                   for p in self.pins)

    def gauges(self):
        return {"standing": self._standing()}

    def state(self):
        return {"mode": self.mode, "phase": self.phase, "frame": self.game.frame + 1, "demo": self.demo,
                "frames": self.game.frames, "totals": self.game.totals(),
                "standing": [p.num for p in self.pins if p.up and not p.out]}
