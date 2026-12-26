"""The AI Camera and a low floor camera (the NoIR, or a low Brio) working together.

The AI Camera, up by the projector, sees everyone on the floor, but works out where their feet
are from a box drawn around them: often a hand's width out sideways, more for someone half out
of its picture or bending over. It can't see a foot come down, and in a dark room it can lose a
small child altogether.

The low camera, at the side of the floor 10-20 cm up, sees legs against the far side. It can't
tell how far away a leg is - only the direction it's in, which it gets almost exactly - and it
sees the moment a foot lands on its touch line.

Together: the AI Camera says who and how far away, the low camera which way and when.

* correct(): the AI Camera's people near a leg's line of sight are moved sideways onto it (their
  distance stays the AI Camera's).
* support(): someone the AI Camera loses (the dark, a toddler crawling) stays on the floor while
  the low camera still sees their legs where they were - for a few seconds since the AI Camera
  last saw them, so a chair leg can't keep a ghost.
* place(): a touch lands under the person whose legs made it, not on the touch line.
* health(): how far apart the two cameras put the same people. Far apart for long means one of
  them needs calibrating again (koi-pond calibrate, or the helper's --setup).

Tuner adapts four settings to the room as it plays, each from what the two cameras see (and keeps
them in fusion.json; `koi-pond fusion relearn` starts again):

* timing - how far apart the two Pis' clocks and frames are: the offset at which moving children's
  legs line up best with the AI Camera's picture of them;
* match width - how far out sideways the AI Camera usually is: wide enough to catch its people,
  no wider, or a leg gets given to the wrong child (and never widened for gaps that look like
  noise rather than legs);
* leg spacing - how far apart one child's two legs look from the low camera, so two children
  side by side aren't taken for one;
* hold time - how long the AI Camera loses someone for before it finds them again;
* prediction - how far to trust a straight-line guess of where a running child will be when the
  picture reaches the floor (they turn suddenly): the share of it that lands nearest where the
  NoIR then sees their legs.

Each moves only on plenty of evidence, part of the way at a time, inside fixed limits.

Drift watches the two cameras agreeing: when they keep putting the same people in different
places, it asks for the AI Camera's alignment check; if that's fine, it's the NoIR that moved, and
its map is learned again (noirmap.py).

A line of sight ("ray") is two floor points in pond pixels: P on the low camera's touch line,
and Q nearer the low camera on the same line. Whatever hides P from the low camera stands
somewhere between the camera and P, on the line through Q and P.
"""
from collections import deque
import json
import logging
import math
import os
import statistics
import time

from .camera import BODY
from .people import POINTER

log = logging.getLogger("koipond")


def offset(x, y, ray):
    """(side, along) of the point (x, y) against a line of sight: how far out to the side of it
    (signed), and how far back from the touch line towards the camera (negative: past the
    line, where the low camera can't see legs). None for a broken ray."""
    (px, py), (qx, qy) = ray
    dx, dy = qx - px, qy - py
    n = math.hypot(dx, dy)
    if not n > 1e-6:
        return None
    ux, uy = dx / n, dy / n
    rx, ry = x - px, y - py
    return rx * uy - ry * ux, rx * ux + ry * uy


def along_ray(ray, along):
    """The point `along` pixels back from the touch line towards the camera."""
    (px, py), (qx, qy) = ray
    n = math.hypot(qx - px, qy - py)
    return px + (qx - px) / n * along, py + (qy - py) / n * along


class Fusion:
    HOLD = 6.0          # s since the AI Camera last saw someone that the low camera alone keeps them
    SIDE = 0.10         # how far to the side of a line of sight (share of the floor's short side) it's theirs
    PAIR = 0.07         # a second ray this close to the first: their other leg
    PAST = 0.04         # how far past the touch line a leg can still hide it (a toe, a heel)

    def __init__(self, size, path=None, tune=False):
        unit = min(size)
        self.unit = unit
        self.side = self.SIDE * unit
        self.pair = self.PAIR * unit
        self.past = self.PAST * unit
        self.hold = self.HOLD
        self.offset = 0.0           # s added to the AI Camera's picture time to find the low camera's frame
        self.gain = 1.0             # share of the tracker's straight-line prediction to use
        self.ai_seen = {}           # person -> when the AI Camera last had them (the scene's clock)
        self.missing = {}           # person -> when the AI Camera lost them, while it hasn't found them again
        self.cut_off = set()        # people whose hold ran out with their legs still seen
        self._reset()
        self.tuner = Tuner(self, path) if tune else None

    def _reset(self):
        self.sides = []             # sideways gaps between the two cameras, for health()
        self.corrected = self.held = self.touches = self.placed = 0
        self.lone = self.unmatched = 0   # one person on the floor and legs seen: and no legs near them

    # -- matching ----------------------------------------------------------------------------
    def _legs(self, x, y, rays):
        """The rays of the legs at (x, y), nearest first: [(side, along, ray)], or []."""
        found = []
        for ray in rays:
            o = offset(x, y, ray)
            if o and abs(o[0]) <= self.side and o[1] >= -self.past:
                found.append((o[0], o[1], ray))
        if not found:
            return []
        found.sort(key=lambda f: abs(f[0]))
        first = found[0][0]
        return [f for f in found if abs(f[0] - first) <= self.pair]

    def _onto(self, x, y, legs):
        """(x, y) moved sideways onto the middle of their legs' lines of sight."""
        spots = [along_ray(ray, along) for _, along, ray in legs]
        return (sum(p[0] for p in spots) / len(spots), sum(p[1] for p in spots) / len(spots))

    # -- the three uses ----------------------------------------------------------------------
    def correct(self, points, rays):
        """The AI Camera's detections (x, y, r, cls, ...) moved sideways onto the low camera's
        lines of sight through them. Pets and toys stay put: the rays are for legs."""
        if not rays:
            return points
        body = [p for p in points if len(p) > 3 and p[3] in BODY]
        if len(body) == 1:              # (did the low camera's legs line up with anyone at all?)
            self.lone += 1
            gate = Tuner.GATE * self.unit
            if not any(o and abs(o[0]) < gate and o[1] >= -self.past
                       for o in (offset(body[0][0], body[0][1], r) for r in rays)):
                self.unmatched += 1
        out = []
        for p in points:
            if len(p) > 3 and p[3] in BODY:
                legs = self._legs(p[0], p[1], rays)
                if legs:
                    x, y = self._onto(p[0], p[1], legs)
                    self.sides.append(math.hypot(x - p[0], y - p[1]))     # (to the middle of their legs)
                    self.corrected += 1
                    p = (x, y, *p[2:])
            out.append(p)
        return out

    def support(self, people, points, rays, now, near):
        """Points for people the AI Camera missed this time whose legs the low camera still sees
        where they were. near: how close a detection has to be to be theirs (the tracker's)."""
        live = set()
        extra = []
        for p in people:
            if p.cls not in BODY:
                continue
            live.add(p.pid)
            self.ai_seen.setdefault(p.pid, p.seen)     # (new to us: the tracker made them from the AI Camera)
            if any(len(q) > 3 and q[3] in BODY and math.hypot(q[0] - p.fx, q[1] - p.fy) < near + p.r
                   for q in points):
                lost = self.missing.pop(p.pid, None)
                if lost is not None and self.tuner and now - lost >= 0.15:
                    self.tuner.found_again(now - lost)     # (how long the AI Camera lost them for)
                self.cut_off.discard(p.pid)
                self.ai_seen[p.pid] = now
                continue
            self.missing.setdefault(p.pid, self.ai_seen[p.pid])
            legs = self._legs(p.fx, p.fy, rays) if rays else []
            if not legs:
                continue
            if now - self.ai_seen[p.pid] > self.hold:
                if p.pid not in self.cut_off and self.tuner:
                    self.tuner.cut_short()                 # (their legs were still there: too short?)
                self.cut_off.add(p.pid)
                continue
            x, y = self._onto(p.fx, p.fy, legs)
            extra.append((x, y, p.r, p.cls, 0.0, 0.0))     # (no size: it mustn't teach kid or adult)
            self.held += 1
        for table in (self.ai_seen, self.missing):
            for pid in [pid for pid in table if pid not in live]:
                del table[pid]
        self.cut_off &= live
        return extra

    def place(self, point, ray, people):
        """Where a touch really was: on its line of sight, as far along as the person (or pet)
        on it. The touch line itself when nobody the AI Camera sees is on it."""
        self.touches += 1
        best = None
        for p in people:
            if p.cls == POINTER:
                continue
            o = offset(p.x, p.y, ray)
            if o and abs(o[0]) <= self.side and o[1] >= -self.past:
                key = (abs(o[0]), max(0.0, o[1]))
                if best is None or key < best[0]:
                    best = (key, o[1])
        if best is None:
            return point
        self.placed += 1
        return along_ray(ray, max(0.0, best[1]))

    def settings(self):
        """The settings in use, as numbers that don't depend on the picture's size."""
        return {"offset_ms": round(self.offset * 1000), "side": round(self.side / self.unit, 3),
                "pair": round(self.pair / self.unit, 3), "hold_s": round(self.hold, 1),
                "gain": round(self.gain, 2)}

    def health(self):
        """Since the last call: how often the two cameras met, and how far apart they put people
        (share of the floor's short side); and the settings in use."""
        h = {"pairs": len(self.sides), "corrected": self.corrected, "held": self.held,
             "touches": self.touches, "placed": self.placed, "lone": self.lone,
             "unmatched": self.unmatched, "tuned": self.settings()}
        if self.sides:
            ordered = sorted(self.sides)
            h["side_med"] = round(statistics.median(ordered) / self.unit, 3)
            h["side_p90"] = round(ordered[math.ceil(0.9 * len(ordered)) - 1] / self.unit, 3)
        self._reset()
        return h


def frame_near(history, at, within):
    """From each low camera's recent frames {source: [(stamp, rays), ...]}, the rays of its frame
    nearest the moment `at` (wall clock), if one is within `within` seconds; None if a camera that
    is sending has none that near."""
    out = []
    for frames in history.values():
        if not frames:
            continue
        stamp, rays = min(frames, key=lambda f: abs(f[0] - at))
        if abs(stamp - at) > within:
            return None
        out += rays
    return out


def p90(values):
    ordered = sorted(values)
    return ordered[math.ceil(0.9 * len(ordered)) - 1]


class Tuner:
    """Finds the best settings for this room from what the two cameras see, as it plays."""
    GRID = [i * 0.03 for i in range(-8, 9)]     # timing offsets tried: -240 ms to +240 ms
    GAINS = [i * 0.1 for i in range(0, 15)]      # shares of the straight-line prediction tried: 0 to 1.4
    EVERY = 60.0            # s between adjustments (the scene's clock)
    SETTLE = 0.35           # s to wait before judging a picture's timing: the low camera's later frames
    GATE = 0.30             # share of the short side: how far off the AI Camera can be and still count
    MOVING = 0.15           # share of the short side per second: moving enough to show the timing
    MIN_TIMING = 300        # moving people's pictures needed to move the timing
    MIN_GAPS = 200          # clear matches needed to move the match width or the leg spacing
    MIN_LOST = 20           # times the AI Camera lost someone, needed to move the hold time
    STEP = 0.5              # how far towards the best value each adjustment goes
    LIMITS = {"offset": (-0.25, 0.25), "side": (0.04, 0.20), "pair": (0.03, 0.12), "hold": (1.5, 12.0),
              "gain": (0.3, 1.3)}

    def __init__(self, fusion, path=None):
        self.f = fusion
        self.path = path
        self.sums = [0.0] * len(self.GRID)
        self.counts = [0] * len(self.GRID)
        self.pending = deque(maxlen=300)     # (picture time, [(x, y)]) waiting for SETTLE
        self.last_sample = -math.inf
        self.gaps = deque(maxlen=2000)       # how far off sideways, in clear matches (share of the short side)
        self.spreads = deque(maxlen=2000)    # how far apart one person's two legs looked
        self.lost = deque(maxlen=500)        # how long the AI Camera lost someone before finding them again
        self.gain_sums = [0.0] * len(self.GAINS)
        self.gain_counts = [0] * len(self.GAINS)
        self.guesses = deque(maxlen=300)     # (when it's shown, x, y, dx, dy): a guess to check later
        self.cut = 0.0                       # holds that ran out with the legs still there (decaying)
        self.ended = 0.0                     # all the AI Camera's losses that ended (decaying)
        self.next_step = None
        self.load()

    # -- evidence ----------------------------------------------------------------------------
    def found_again(self, seconds):
        self.lost.append(seconds)
        self.ended += 1

    def cut_short(self):
        self.cut += 1
        self.ended += 1

    def observe(self, at, points, people, history, wall, near):
        """One AI Camera picture (taken at `at`, wall clock): its people, the tracker's people
        before it (for their speeds), and the low cameras' recent frames."""
        f, u = self.f, self.f.unit
        gate = self.GATE * u
        body = [p for p in points if len(p) > 3 and p[3] in BODY]
        if body and history:
            rays = frame_near(history, at + f.offset, 0.1) or []
            for i, p in enumerate(body):
                alone = all(math.dist(q[:2], p[:2]) >= gate for j, q in enumerate(body) if j != i)
                if rays and alone:
                    self._clear_match(p, rays, gate)
                if at - self.last_sample < 0.1 or not rays or not alone:
                    continue
                # (timing: someone moving, with nobody beside them - another child's legs, moving with
                # theirs, would line up best at the wrong timing)
                speed = max((math.hypot(t.vx, t.vy) for t in people
                             if math.hypot(t.fx - p[0], t.fy - p[1]) < near + t.r), default=0.0)
                if speed >= self.MOVING * u and self._side_gap(p, rays, gate) < gate:
                    self.pending.append((at, (p[0], p[1])))
                    self.last_sample = at
        while self.pending and wall - self.pending[0][0] >= self.SETTLE:
            t, (x, y) = self.pending.popleft()
            gaps = []
            for d in self.GRID:
                g = self._gap_between(history, t + d, (x, y), gate)
                if g is None:
                    break
                gaps.append(g)
            if len(gaps) == len(self.GRID):
                for i, g in enumerate(gaps):
                    self.sums[i] += g
                    self.counts[i] += 1
        self._check_guesses(history, wall, gate)

    def predicted(self, at, people, ahead, limit, still_speed):
        """After the tracker's update for a picture taken at `at` (wall clock): each child running
        about on their own, where the pond will draw them (fx, fy plus the straight-line guess, at
        each gain), to check against the NoIR's legs when the picture reaches the floor."""
        u = self.f.unit
        gate = self.GATE * u
        for p in (p for p in people if p.cls in BODY):
            speed = math.hypot(p.vx, p.vy)
            if speed < self.MOVING * u or any(q is not p and q.cls in BODY and math.hypot(q.fx - p.fx, q.fy - p.fy) < gate
                                               for q in people):
                continue
            k = min(1.0, max(0.0, speed / still_speed - 1.0))
            h = min(limit, max(0.0, p.lag + ahead))
            if h <= 0 or k <= 0:
                continue
            self.guesses.append((at + h, p.fx, p.fy, p.vx * h * k, p.vy * h * k))

    def _check_guesses(self, history, wall, gate):
        while self.guesses and wall - self.guesses[0][0] - self.f.offset >= self.SETTLE:
            t, x, y, dx, dy = self.guesses.popleft()
            gaps = []
            for g in self.GAINS:
                gap = self._gap_between(history, t + self.f.offset, (x + g * dx, y + g * dy), gate)
                if gap is None:
                    break
                gaps.append(gap)
            if len(gaps) == len(self.GAINS):
                for i, gap in enumerate(gaps):
                    self.gain_sums[i] += gap
                    self.gain_counts[i] += 1

    def _gap_between(self, history, t, p, gate):
        """The sideways gap at the moment t, between each low camera's frames either side of it
        (in proportion: the frames come every 30-70 ms, too coarse on their own to time by).
        None when a camera has no frames both sides of t."""
        best = None
        for frames in history.values():
            before = max((f for f in frames if f[0] <= t), key=lambda f: f[0], default=None)
            after = min((f for f in frames if f[0] > t), key=lambda f: f[0], default=None)
            if before is None or after is None or after[0] - before[0] > 0.15:
                return None
            w = (t - before[0]) / (after[0] - before[0])
            g = (1 - w) * self._side_gap(p, before[1], gate) + w * self._side_gap(p, after[1], gate)
            best = g if best is None else min(best, g)
        return best

    def _side_gap(self, p, rays, gate):
        """How far sideways the middle of the nearest person's legs is (at most the gate). The
        middle, not the nearest leg: the AI Camera gives a person's middle, and a timing that
        slides one leg onto it would look best otherwise."""
        reach = min(gate, self.f.side) + self.f.pair       # (another child's legs further out don't count)
        sides = [o[0] for o in (offset(p[0], p[1], r) for r in rays)
                 if o and o[1] >= -self.f.past and abs(o[0]) < reach]
        if not sides:
            return gate
        first = min(sides, key=abs)
        legs = [s for s in sides if abs(s - first) <= self.f.pair]
        return min(gate, abs(sum(legs) / len(legs)))

    def _clear_match(self, p, rays, gate):
        """One person on their own, and only their own legs nearby: how far off sideways the AI
        Camera was, and how far apart their legs looked."""
        sides = sorted(o[0] for o in (offset(p[0], p[1], r) for r in rays)
                       if o and o[1] >= -self.f.past and abs(o[0]) < gate)
        if not sides:
            return
        if sides[-1] - sides[0] > self.LIMITS["pair"][1] * self.f.unit:
            return          # (legs of two people, or a leg and something else: not clear)
        self.gaps.append(abs(sides[0] + sides[-1]) / 2 / self.f.unit)
        if len(sides) >= 2:
            self.spreads.append((sides[-1] - sides[0]) / self.f.unit)

    # -- adjusting ---------------------------------------------------------------------------
    def step(self, now, force=False):
        """Every EVERY seconds: move each setting part of the way towards its best value, when
        there's enough evidence. Returns what changed (or {}). force: now (the walk's end)."""
        if self.next_step is None:
            self.next_step = now + self.EVERY
        if now < self.next_step and not force:
            return {}
        self.next_step = now + self.EVERY
        f, u = self.f, self.f.unit
        before = f.settings()
        lo, hi = self.LIMITS["offset"]
        if min(self.counts) >= self.MIN_TIMING:
            cost = [s / c for s, c in zip(self.sums, self.counts)]
            i = min(range(len(cost)), key=cost.__getitem__)
            best = self._bottom(self.sums, self.counts, self.GRID)
            here = min(range(len(cost)), key=lambda j: abs(self.GRID[j] - f.offset))
            if cost[i] < 0.95 * cost[here]:
                f.offset = min(hi, max(lo, f.offset + self.STEP * (best - f.offset)))
            self.sums = [s / 2 for s in self.sums]      # (newer evidence counts more)
            self.counts = [c // 2 for c in self.counts]
        if len(self.gaps) >= self.MIN_GAPS:
            # 3.5 times the usual gap: nine in ten of a child's own legs, with room to spare (for an
            # AI Camera that's off by a bell curve), and the median isn't pulled about by the odd
            # wrong leg. Gaps spread evenly over the gate look like noise, not matches (a NoIR seeing
            # the moving picture, say): then the width isn't widened to take more of it in.
            usual = statistics.median(self.gaps)
            if usual < 0.35 * self.GATE:
                lo, hi = self.LIMITS["side"]
                target = min(hi, max(lo, 3.5 * usual)) * u
                f.side += self.STEP * (target - f.side)
        if len(self.spreads) >= self.MIN_GAPS:
            lo, hi = self.LIMITS["pair"]
            target = min(hi, max(lo, 1.3 * p90(self.spreads))) * u
            f.pair += self.STEP * (target - f.pair)
        if min(self.gain_counts) >= self.MIN_TIMING:
            lo, hi = self.LIMITS["gain"]
            best = self._bottom(self.gain_sums, self.gain_counts, self.GAINS)
            cost = [s / c for s, c in zip(self.gain_sums, self.gain_counts)]
            here = min(range(len(cost)), key=lambda j: abs(self.GAINS[j] - f.gain))
            if min(cost) < 0.95 * cost[here]:
                f.gain = min(hi, max(lo, f.gain + self.STEP * (best - f.gain)))
            self.gain_sums = [s / 2 for s in self.gain_sums]
            self.gain_counts = [c // 2 for c in self.gain_counts]
        if self.ended >= self.MIN_LOST:
            lo, hi = self.LIMITS["hold"]
            if self.cut > 0.1 * self.ended:          # holds running out while their legs are still there
                target = min(hi, f.hold * 1.25)
            elif len(self.lost) >= self.MIN_LOST:
                target = min(hi, max(lo, 1.25 * p90(self.lost)))
            else:
                target = f.hold
            f.hold += self.STEP * (target - f.hold)
            self.cut, self.ended = self.cut / 2, self.ended / 2
        after = f.settings()
        changed = {k: v for k, v in after.items() if v != before[k]}
        if changed:
            self.save()
        return changed

    @staticmethod
    def _bottom(sums, counts, grid):
        """The grid value with the lowest average cost, between grid points: the bottom of a
        parabola through it and its neighbours."""
        cost = [s / c for s, c in zip(sums, counts)]
        i = min(range(len(cost)), key=cost.__getitem__)
        best = grid[i]
        if 0 < i < len(cost) - 1:
            a, b, c = cost[i - 1], cost[i], cost[i + 1]
            if a + c - 2 * b > 1e-9:
                best += 0.5 * (a - c) / (a + c - 2 * b) * (grid[1] - grid[0])
        return best

    # -- keeping what it learned -------------------------------------------------------------
    def save(self):
        if self.path is None:
            return
        data = dict(self.f.settings(), saved=round(time.time()))
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(data))
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("Couldn't save the two cameras' settings (%s)", e)

    def load(self):
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text())
            values = {"offset": float(data["offset_ms"]) / 1000, "side": float(data["side"]),
                      "pair": float(data["pair"]), "hold": float(data["hold_s"]),
                      "gain": float(data.get("gain", 1.0))}     # (not in a 2.13 file)
            for key, v in values.items():
                lo, hi = self.LIMITS[key]
                if not lo <= v <= hi:
                    raise ValueError(f"{key} {v} outside {lo}..{hi}")
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            log.warning("Two cameras: couldn't use %s (%s) - learning the settings again", self.path, e)
            return
        f, u = self.f, self.f.unit
        f.offset, f.side, f.pair, f.hold = values["offset"], values["side"] * u, values["pair"] * u, values["hold"]
        f.gain = values["gain"]
        log.info("Two cameras: using the settings learned before: %s", f.settings())


DISAGREE = 0.08     # the two cameras a twelfth of the floor apart on the same people (diagnostics uses it too)


class Drift:
    """The two cameras keep putting the same people in different places, or the NoIR's legs stop
    lining up with anyone: something moved. The AI Camera is checked first (its alignment check,
    the next time the floor is clear), since it can put itself right; if it's fine, the NoIR is
    the one that moved, and its map is learned again. At most one repair every half hour."""
    WINDOWS = 3         # metrics windows in a row
    REST = 1800.0       # s between repairs

    def __init__(self):
        self.bad = 0
        self.checking = False
        self.next_ok = -math.inf

    def window(self, health, now):
        """A metrics window's fusion health: "check" when it's time to check the AI Camera."""
        pairs = health.get("pairs", 0) if isinstance(health.get("pairs"), int) else 0
        lone, unmatched = health.get("lone", 0), health.get("unmatched", 0)
        apart = pairs >= 10 and (health.get("side_med") or 0) > DISAGREE
        missing = isinstance(lone, int) and isinstance(unmatched, int) and lone >= 30 and unmatched > 0.6 * lone
        if apart or missing:
            self.bad += 1
        elif pairs >= 10:
            self.bad = 0
        if not self.checking and self.bad >= self.WINDOWS and now >= self.next_ok:
            self.checking = True
            return "check"
        return None

    def checked(self, result, now):
        """The alignment check's result: "relearn" when the AI Camera was fine (the NoIR moved)."""
        if not self.checking or result.get("aborted"):
            return None
        self.checking, self.bad, self.next_ok = False, 0, now + self.REST
        if result.get("moved"):
            return None             # (the AI Camera had moved: realigned, so they agree again)
        return "relearn" if result.get("ok") else None
