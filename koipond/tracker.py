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
        # Counters bumped by the camera thread, read by the metrics logger
        self.counters = {"frames": 0, "inferences": 0, "points": 0, "errors": 0}

    def publish(self, points, kind):
        with self._lock:
            self._points = points
            self._stamp = time.monotonic()
            self.kind = kind

    def set_status(self, status):
        with self._lock:
            self._status = status

    def snapshot(self):
        with self._lock:
            return self._points, self._stamp, self._status, self.kind


class Person:
    __slots__ = ("pid", "x", "y", "r", "vx", "vy", "seen", "still_since", "travel", "is_new",
                 "born", "start", "distance", "calm_time", "max_speed", "max_feeding", "cls")

    def __init__(self, pid, x, y, r, now, cls=0):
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

    def summary(self):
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
        }


class PeopleTracker:
    def __init__(self, keep=0.8, match_dist=170.0, still_speed=40.0, smoothing=0.45):
        self.keep = keep
        self.match_dist = match_dist
        self.still_speed = still_speed
        self.alpha = smoothing
        self.people = []
        self.departed = []  # people who left since the caller last emptied this
        self._next = 1

    def update(self, points, now):
        """points: iterable of (x, y, radius[, class]) in canvas coordinates."""
        points = [(p[0], p[1], p[2], p[3] if len(p) > 3 else 0) for p in points]
        pairs = []
        for i, (x, y, _, _) in enumerate(points):
            for p in self.people:
                d = math.hypot(p.x - x, p.y - y)
                if d < self.match_dist + p.r:
                    pairs.append((d, i, p))
        pairs.sort(key=lambda t: t[0])
        used_pts, used_people = set(), set()
        for d, i, p in pairs:
            if i in used_pts or p.pid in used_people:
                continue
            used_pts.add(i)
            used_people.add(p.pid)
            x, y, r, cls = points[i]
            p.cls = cls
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
        for i, (x, y, r, cls) in enumerate(points):
            if i not in used_pts:
                self.people.append(Person(self._next, x, y, r, now, cls))
                self._next += 1
        return self.expire(now)

    def expire(self, now):
        keep = []
        for p in self.people:
            (keep if now - p.seen <= self.keep else self.departed).append(p)
        self.people = keep
        return keep
