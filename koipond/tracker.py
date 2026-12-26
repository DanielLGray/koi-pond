"""Turns raw camera detections into stable 'people' with speed and stillness."""
from __future__ import annotations

import math
import threading
import time


class SharedDetections:
    """Hand-off between the camera thread and the render loop."""

    def __init__(self):
        self._lock = threading.Lock()
        self._points = []
        self._stamp = 0.0
        self._status = "camera off"
        self.kind = "none"
        self.photometric = 1.0
        # Counters bumped by the camera thread, read by the metrics logger
        self.counters = {"frames": 0, "dropped_estimate": 0, "inferences": 0, "points": 0, "errors": 0}
        self._check_frames = {}
        self._lag_frames = []
        self._moved = None
        self.captured = 0.0     # when the camera took the picture behind the latest points (monotonic)
        self.candidates = []    # the picture's people and pets at any score: (x, y, cls, score)
        self.lux = None         # the camera's idea of the room's light (libcamera), when it has one
        self._lens = []         # lens samples (detail, contrast, mean) with nobody in the picture (care.py)

    def publish(self, points, kind, captured=None, candidates=None, lux=None):
        """captured: when the picture was taken (time.monotonic's clock: the camera's own timestamps
        use the same one). Anything that doesn't look right is taken as now. candidates: everyone
        it saw at any score, counted or not (for referee.py, which tunes the threshold)."""
        with self._lock:
            now = time.monotonic()
            self._points = points
            self._stamp = now
            self.kind = kind
            ok = captured is not None and 0.0 <= now - captured < 1.0
            self.captured = captured if ok else now
            self.candidates = candidates or []
            self.lux = lux

    def set_status(self, status):
        with self._lock:
            self._status = status

    def set_photometric(self, value):
        with self._lock:
            self.photometric = max(0.85, min(1.0, float(value)))

    def set_lens(self, detail, contrast, mean):
        with self._lock:
            self._lens = (self._lens + [(float(detail), float(contrast), float(mean))])[-16:]

    def take_lens(self):
        with self._lock:
            out, self._lens = self._lens, []
            return out

    def snapshot(self):
        with self._lock:
            return self._points, self._stamp, self._status, self.kind

    # the alignment check (aligncheck.py): pictures it asked for, and moves the camera noticed
    def check_frame(self, rid, gray):
        with self._lock:
            frames = self._check_frames
            frames[rid] = gray
            for old in sorted(frames)[:-4]:    # only the latest few are ever wanted
                del frames[old]

    def take_check_frame(self, rid):
        with self._lock:
            return self._check_frames.pop(rid, None)

    def lag_frame(self, small, stamp, exposure):
        """A small picture sent every frame while the alignment check times the projector."""
        with self._lock:
            self._lag_frames.append((small, stamp, exposure))
            del self._lag_frames[:-40]

    def take_lag_frames(self):
        with self._lock:
            out, self._lag_frames = self._lag_frames, []
            return out

    def camera_moved(self, H, info):
        with self._lock:
            self._moved = (H, info)

    def take_camera_moved(self):
        with self._lock:
            moved, self._moved = self._moved, None
            return moved


SIZE_SAMPLES = 45  # ~3 s of camera frames: enough to average out a bend or a wave


class Person:
    __slots__ = ("pid", "x", "y", "r", "vx", "vy", "seen", "still_since", "travel", "is_new",
                 "born", "start", "distance", "calm_time", "max_speed", "max_feeding", "cls",
                 "sizes", "kind", "kinds_seen", "path", "path_dt", "fx", "fy", "lag", "heights", "height_m")

    def __init__(self, pid, x, y, r, now, cls=0, size=0.0, height=0.0):
        self.pid = pid
        self.cls = cls  # detection class: 0 person, 16 cat, 17 dog, 36 sports ball, -1 motion blob
        # fx, fy: where the camera puts them (smoothed). x, y: where the pond shows them - the same,
        # moved on by how far they'll have walked by the time the picture reaches the floor
        # (PeopleTracker.predict)
        self.x, self.y, self.r = x, y, r
        self.fx, self.fy = x, y
        self.lag = 0.0         # how old the camera's picture was when they were last updated (s)
        self.heights = [height] if height else []
        self.height_m = 0.0    # how tall the camera thinks they are (0: not known yet)
        self.vx = self.vy = 0.0
        self.seen = now
        self.still_since = now
        self.travel = 0.0      # distance since the last footstep ripple
        self.is_new = True
        # Stats for the visitor log
        self.born = now
        self.start = (x, y)
        self.distance = 0.0
        self.calm_time = 0.0
        self.max_speed = 0.0
        self.max_feeding = 0
        # How big they look from the ceiling (fraction of the picture height): kids vs grown-ups
        self.sizes = [size] if size else []
        self.kind = None
        self.kinds_seen = set()
        self.path = None      # [[seconds since arriving, x, y], ...] when the tracker records paths
        self.path_dt = 0.5

    def add_size(self, size):
        if size:
            self.sizes.append(size)
            if len(self.sizes) > SIZE_SAMPLES:
                del self.sizes[0]

    def add_height(self, h):
        """A height from the camera (metres): the middle of the last few, once there are three."""
        if h:
            self.heights.append(h)
            if len(self.heights) > SIZE_SAMPLES:
                del self.heights[0]
        if len(self.heights) >= 3:
            s = sorted(self.heights)
            self.height_m = s[len(s) // 2]

    def summary(self):
        s = sorted(self.sizes)
        return {
            "pid": self.pid,
            "dwell_s": round(self.seen - self.born, 2),
            "distance_px": round(self.distance),
            "calm_s": round(self.calm_time, 1),
            "max_speed": round(self.max_speed),
            "max_feeding": self.max_feeding,
            "start": [round(self.start[0]), round(self.start[1])],
            "end": [round(self.x), round(self.y)],
            "r": round(self.r),
            "cls": self.cls,
            "kind": self.kind,
            "kinds_seen": sorted(self.kinds_seen),
            "size_med": round(s[len(s) // 2], 4) if s else None,
            "size_lo": round(s[len(s) // 10], 4) if s else None,
            "size_hi": round(s[(len(s) * 9) // 10], 4) if s else None,
            "size_n": len(s),
            **({"height_m": round(self.height_m, 2)} if self.height_m else {}),
            **({"path": self.path} if self.path else {}),
        }

    def note_path(self, now, limit=240):
        """Record where they are every path_dt seconds; when the list is full, keep every other
        point and double the spacing (so a long visit is still covered start to end)."""
        if self.path is None:
            self.path = []
        t = round(now - self.born, 1)
        if self.path and t - self.path[-1][0] < self.path_dt:
            return
        self.path.append([t, int(self.x), int(self.y)])
        if len(self.path) >= limit:
            self.path = self.path[::2]
            self.path_dt *= 2


class PeopleTracker:
    """Joins each frame's detections into people with an id, a velocity and a "still since".

    hold_still: motion detection only sees what moves, so someone who stops walking vanishes
    from it within a second - yet standing still is how you call the koi. A motion-detected
    person who disappears while (nearly) still, away from the edges, is kept for up to this
    many seconds, until they move again (and are seen) or the time runs out. Someone leaving
    has to walk out, and is seen doing it."""

    def __init__(self, keep=0.8, match_dist=170.0, still_speed=40.0, smoothing=0.45, hold_still=0.0, area=None):
        self.keep = keep
        self.hold_still = float(hold_still)
        self.area = area
        self.match_dist = match_dist
        self.still_speed = still_speed
        self.alpha = smoothing
        self.people = []
        self.departed = []  # people who left since the caller last emptied this
        self._next = 1
        self.paths = False  # study mode: remember each visitor's path for the log

    def update(self, points, now, lag=0.0):
        """points: iterable of (x, y, radius[, class[, size[, height]]]) in canvas coordinates. size
        is how big the detection looked, as a fraction of the picture height (0 = unknown); height
        how tall the camera worked out they are, in metres (0 = unknown). lag: how old the picture
        behind the points is (seconds)."""
        points = [(p[0], p[1], p[2], p[3] if len(p) > 3 else 0, p[4] if len(p) > 4 else 0.0,
                   p[5] if len(p) > 5 else 0.0) for p in points
                  if math.isfinite(p[0]) and math.isfinite(p[1]) and math.isfinite(p[2])]   # a bad mapping
        pairs = []
        for i, (x, y, _, cls, *_) in enumerate(points):
            for p in self.people:
                if p.cls != cls and not (p.cls in (0, 101, 102) and cls in (0, 101, 102)):
                    continue  # never carry size history between a toy, pet and person
                d = math.hypot(p.fx - x, p.fy - y)
                if d < self.match_dist + p.r:
                    # Prefer the track moving towards this observation at crossings.
                    lead = min(.12, max(0., now - p.seen))
                    ahead = math.hypot(p.fx + lead*p.vx - x, p.fy + lead*p.vy - y)
                    pairs.append((.3 * d + .7 * ahead, i, p))
        pairs.sort(key=lambda t: t[0])
        used_pts, used_people = set(), set()
        for d, i, p in pairs:
            if i in used_pts or p.pid in used_people:
                continue
            used_pts.add(i)
            used_people.add(p.pid)
            x, y, r, cls, size, height = points[i]
            p.cls = cls
            p.add_size(size)
            p.add_height(height)
            dt = max(1e-3, now - p.seen)
            nx = p.fx + (x - p.fx) * self.alpha
            ny = p.fy + (y - p.fy) * self.alpha
            vx, vy = (nx - p.fx) / dt, (ny - p.fy) / dt
            p.vx = p.vx * 0.5 + vx * 0.5
            p.vy = p.vy * 0.5 + vy * 0.5
            speed = math.hypot(p.vx, p.vy)
            if speed > self.still_speed:
                p.still_since = now
                step = math.hypot(nx - p.fx, ny - p.fy)
                p.travel += step
                p.distance += step
            p.max_speed = max(p.max_speed, speed)
            p.fx, p.fy = p.x, p.y = nx, ny
            p.r = p.r * 0.8 + r * 0.2
            p.seen = now
            p.lag = lag
        for i, (x, y, r, cls, size, height) in enumerate(points):
            if i not in used_pts:
                p = Person(self._next, x, y, r, now, cls, size, height)
                p.lag = lag
                self.people.append(p)
                self._next += 1
        if self.paths:
            for p in self.people:
                if p.seen == now:
                    p.note_path(now)
        return self.expire(now)

    def predict(self, now, ahead, limit=0.25, gain=1.0):
        """Show everyone where they'll be when the picture reaches the floor, not where the camera
        saw them. The camera's picture is already `lag` old when it arrives, the smoothing trails a
        little, and drawing plus the projector add `ahead` seconds more: a child running at 2 m/s
        is a hand's width further on by then. Only for people really moving (someone standing
        still mustn't wobble), and never more than `limit` seconds ahead. gain: how much of that
        to trust (learned from the NoIR, which sees where they really got to: fusion.Tuner) -
        children turn on a sixpence, so straight-line guesses can overshoot."""
        for p in self.people:
            k = self.moving(p) * gain
            t = self.horizon(p, now, ahead, limit)
            p.x = p.fx + p.vx * t * k
            p.y = p.fy + p.vy * t * k
        return self.people

    def moving(self, p):
        """0 when standing still, 1 at twice still_speed."""
        return min(1.0, max(0.0, math.hypot(p.vx, p.vy) / self.still_speed - 1.0))

    @staticmethod
    def horizon(p, now, ahead, limit):
        return min(limit, max(0.0, (now - p.seen) + p.lag + ahead))

    def smoothing_lag(self, interval):
        """How far behind the smoothing leaves a steadily moving person, in seconds, for camera
        results `interval` seconds apart."""
        return (1.0 - self.alpha) / self.alpha * max(0.0, interval)

    def _held(self, p):
        if not self.hold_still or p.cls != -1 or math.hypot(p.vx, p.vy) > self.still_speed:
            return False
        if self.area:
            w, h = self.area
            m = 0.08 * min(w, h)
            return m < p.fx < w - m and m < p.fy < h - m
        return True

    def expire(self, now):
        keep = []
        for p in self.people:
            limit = self.hold_still if self._held(p) else self.keep
            (keep if now - p.seen <= limit else self.departed).append(p)
        self.people = keep
        return keep
