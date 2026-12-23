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
        self._moved = None

    def publish(self, points, kind):
        with self._lock:
            self._points = points
            self._stamp = time.monotonic()
            self.kind = kind

    def set_status(self, status):
        with self._lock:
            self._status = status

    def set_photometric(self, value):
        with self._lock:
            self.photometric = max(0.85, min(1.0, float(value)))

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
                 "sizes", "kind", "kinds_seen", "path", "path_dt")

    def __init__(self, pid, x, y, r, now, cls=0, size=0.0):
        self.pid = pid
        self.cls = cls  # detection class: 0 person, 16 cat, 17 dog, 36 sports ball, -1 motion blob
        self.x, self.y, self.r = x, y, r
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

    def update(self, points, now):
        """points: iterable of (x, y, radius[, class[, size]]) in canvas coordinates. size is how
        big the detection looked, as a fraction of the picture height (0 = unknown)."""
        points = [(p[0], p[1], p[2], p[3] if len(p) > 3 else 0, p[4] if len(p) > 4 else 0.0) for p in points
                  if math.isfinite(p[0]) and math.isfinite(p[1]) and math.isfinite(p[2])]   # a bad mapping
        pairs = []
        for i, (x, y, _, cls, _) in enumerate(points):
            for p in self.people:
                if p.cls != cls and not (p.cls in (0, 101, 102) and cls in (0, 101, 102)):
                    continue  # never carry size history between a toy, pet and person
                d = math.hypot(p.x - x, p.y - y)
                if d < self.match_dist + p.r:
                    # Prefer the track moving towards this observation at crossings.
                    lead = min(.12, max(0., now - p.seen))
                    ahead = math.hypot(p.x + lead*p.vx - x, p.y + lead*p.vy - y)
                    pairs.append((.3 * d + .7 * ahead, i, p))
        pairs.sort(key=lambda t: t[0])
        used_pts, used_people = set(), set()
        for d, i, p in pairs:
            if i in used_pts or p.pid in used_people:
                continue
            used_pts.add(i)
            used_people.add(p.pid)
            x, y, r, cls, size = points[i]
            p.cls = cls
            p.add_size(size)
            dt = max(1e-3, now - p.seen)
            nx = p.x + (x - p.x) * self.alpha
            ny = p.y + (y - p.y) * self.alpha
            vx, vy = (nx - p.x) / dt, (ny - p.y) / dt
            p.vx = p.vx * 0.5 + vx * 0.5
            p.vy = p.vy * 0.5 + vy * 0.5
            speed = math.hypot(p.vx, p.vy)
            if speed > self.still_speed:
                p.still_since = now
                step = math.hypot(nx - p.x, ny - p.y)
                p.travel += step
                p.distance += step
            p.max_speed = max(p.max_speed, speed)
            p.x, p.y = nx, ny
            p.r = p.r * 0.8 + r * 0.2
            p.seen = now
        for i, (x, y, r, cls, size) in enumerate(points):
            if i not in used_pts:
                self.people.append(Person(self._next, x, y, r, now, cls, size))
                self._next += 1
        if self.paths:
            for p in self.people:
                if p.seen == now:
                    p.note_path(now)
        return self.expire(now)

    def _held(self, p):
        if not self.hold_still or p.cls != -1 or math.hypot(p.vx, p.vy) > self.still_speed:
            return False
        if self.area:
            w, h = self.area
            m = 0.08 * min(w, h)
            return m < p.x < w - m and m < p.y < h - m
        return True

    def expire(self, now):
        keep = []
        for p in self.people:
            limit = self.hold_still if self._held(p) else self.keep
            (keep if now - p.seen <= limit else self.departed).append(p)
        self.people = keep
        return keep
